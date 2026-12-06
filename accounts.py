import os
import re
import secrets
import sqlite3
import time

from flask import request, session
from werkzeug.security import check_password_hash, generate_password_hash

from common import (
    APP_START_TIME,
    DB_PATH,
    MAX_ACCOUNT_LENGTH,
    MAX_NICKNAME_LENGTH,
    MAX_REASON_LENGTH,
    TARGET_GROUP_ID,
    LimitedDict,
    db_row,
    db_rows,
    db_run,
    db_value,
    filter_emoji,
    format_size,
    has_banned_word,
    online_accounts,
    online_sessions,
)
from location import get_ip_location
from qq import bot_say, onebot, text_seg

ACCOUNT_RE = re.compile(rf"^[A-Za-z0-9_]{{3,{MAX_ACCOUNT_LENGTH}}}$")
MAX_TOTAL_ACCOUNTS = 500
MAX_ACCOUNTS_PER_IP = 1
MAX_PENDING_ACCOUNTS = 20
REGISTER_COOLDOWN = 30
MAX_LOGIN_FAILURES = 5
USERS_PER_PAGE = 30

ADMIN_HELP = (
    "[指令] 仅群主/管理员可用:\n"
    "待审核 | 通过 账号 | 拒绝 账号\n"
    "封禁 账号 | 解封 账号 | 删号 账号\n"
    "重置密码 账号 | 用户列表 | 状态\n"
    "删文件 文件名"
)
ADMIN_COMMAND_RE = re.compile(
    r"^(通过|拒绝|删号|封禁|解封|重置密码|待审核|用户列表|状态|帮助|删文件)(?:\s+(.+))?$",
    flags=re.DOTALL,
)
NO_ARG_COMMANDS = {"待审核", "状态", "帮助"}
FREE_ARG_COMMANDS = {"用户列表", "删文件"}

last_register_time = 0
login_failures = LimitedDict(1000, 300)


def get_real_ip():
    forwarded = request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
    return forwarded or request.remote_addr


def get_user(account):
    return db_row("SELECT * FROM users WHERE account = ?", (account,))


def nickname(account):
    return db_value("SELECT nickname FROM users WHERE account = ?", (account,))


def get_active_account():
    account = session.get("account")
    user = get_user(account) if account else None
    if not user or user["status"] != "active":
        return None
    return account


def update_user(account, field, value):
    db_run(f"UPDATE users SET {field} = ? WHERE account = ?", (value, account))


def hash_password(password):
    return generate_password_hash(password, method="pbkdf2:sha256")


def process_login_form():
    account = request.form.get("account", "").strip()
    password = request.form.get("password", "").strip()

    if not account or not password:
        return False, "账号和密码不能为空。", None
    if not ACCOUNT_RE.match(account):
        return False, f"账号须为3-{MAX_ACCOUNT_LENGTH}位字母、数字或下划线。", None

    if "register_btn" in request.form:
        ok, msg = register_account(account, password, request.form.get("reason", ""))
        return (False, None, msg) if ok else (False, msg, None)

    error = try_login(account, password)
    return error is None, error, None


def try_login(account, password):
    if login_failures.get(account, 0) >= MAX_LOGIN_FAILURES:
        return "失败次数过多，请5分钟后再试。"

    user = get_user(account)
    if not user or not check_password_hash(user["password"], password):
        login_failures[account] = login_failures.get(account, 0) + 1
        return "账号或密码错误。"
    if user["status"] == "pending":
        return "账号正在审核中，请等待群管理员通过。"
    if user["status"] == "banned":
        return "账号已被封禁。"

    login_failures.pop(account, None)
    session.permanent = True
    session["account"] = account
    return None


def register_account(account, password, reason):
    global last_register_time

    reason = re.sub(r"\s+", " ", filter_emoji(reason)).strip()
    if not reason:
        return False, "注册需要填写申请理由。"
    if len(reason) > MAX_REASON_LENGTH:
        return False, f"申请理由不能超过{MAX_REASON_LENGTH}字。"
    if has_banned_word(reason):
        return False, "申请理由包含违规词。"
    if db_value("SELECT COUNT(*) FROM users") >= MAX_TOTAL_ACCOUNTS:
        return False, "注册名额已满，暂停注册。"
    if get_user(account):
        return False, "账号已存在，请直接登录。"

    client_ip = get_real_ip()
    if db_value("SELECT COUNT(*) FROM users WHERE ip = ?", (client_ip,)) >= MAX_ACCOUNTS_PER_IP:
        return False, "你的IP注册账号数已达上限。"
    if db_value("SELECT COUNT(*) FROM users WHERE status = 'pending'") >= MAX_PENDING_ACCOUNTS:
        return False, "待审核人数过多，请稍后再试。"
    if time.time() - last_register_time < REGISTER_COOLDOWN:
        return False, "注册太频繁，请稍后再试。"
    last_register_time = time.time()

    location = get_ip_location(client_ip)
    try:
        db_run(
            "INSERT INTO users (account, password, nickname, ip, status, reason, location, time) "
            "VALUES (?, ?, ?, ?, 'pending', ?, ?, ?)",
            (account, hash_password(password), account, client_ip, reason, location, time.time()),
        )
    except sqlite3.IntegrityError:
        return False, "账号已存在，请直接登录。"

    bot_say(
        f"[注册申请] 账号: {account}\n"
        f"来自: {location}\n"
        f"理由: {reason}\n"
        f"群主/管理员回复「通过 {account}」或「拒绝 {account}」"
    )
    return True, "申请已提交，请等待群管理员审核。"


def clean_nickname(raw):
    name = re.sub(r"\[.*?\]", "", filter_emoji(raw.strip()))
    name = re.sub(r"[\[\]\s]+", " ", name).strip()[:MAX_NICKNAME_LENGTH].strip()
    if not name:
        return None, "昵称不能为空，也不能全是特殊字符。"
    if has_banned_word(name):
        return None, "昵称包含违规词。"
    return name, None


def set_nickname(account, raw):
    name, error = clean_nickname(raw)
    if error:
        return None, error
    update_user(account, "nickname", name)
    return name, None


def is_group_manager(data):
    sender = data["sender"]
    role = sender.get("role")
    if not role:
        try:
            payload = {"group_id": TARGET_GROUP_ID, "user_id": int(sender["user_id"]), "no_cache": True}
            role = (onebot("get_group_member_info", payload, timeout=2).get("data") or {}).get("role")
        except Exception as e:
            print(f"[群指令] 查询群成员身份失败: {e}")
    return role in ("owner", "admin")


def send_private(qq, text):
    try:
        payload = {"user_id": int(qq), "group_id": TARGET_GROUP_ID, "message": [text_seg(text)]}
        return onebot("send_private_msg", payload, timeout=5).get("status") == "ok"
    except Exception as e:
        print(f"[群指令] 机器人私聊失败: {e}")
        return False


def list_pending():
    pending = db_rows("SELECT account, location, reason FROM users WHERE status = 'pending' ORDER BY time")
    if not pending:
        return "[审核] 目前没有待审核的账号。"
    lines = [f"[审核] 待审核{len(pending)}个:"]
    lines += [f"{u['account']} ({u['location']}): {u['reason']}" for u in pending[:10]]
    if len(pending) > 10:
        lines.append("……其余请处理完后再查看")
    return "\n".join(lines)


def list_users(arg):
    total = db_value("SELECT COUNT(*) FROM users WHERE status != 'pending'")
    if not total:
        return "[账号] 还没有正式用户。"
    total_pages = (total + USERS_PER_PAGE - 1) // USERS_PER_PAGE
    page = min(max(int(arg), 1), total_pages) if arg.isdigit() else 1
    users = db_rows(
        "SELECT account, nickname, status FROM users WHERE status != 'pending' "
        "ORDER BY lower(account) LIMIT ? OFFSET ?",
        (USERS_PER_PAGE, (page - 1) * USERS_PER_PAGE),
    )
    lines = [f"[账号] 共{total}个，第{page}/{total_pages}页:"]
    for u in users:
        name = f" / {u['nickname']}" if u["nickname"] != u["account"] else ""
        mark = " (已封禁)" if u["status"] == "banned" else ""
        lines.append(f"{u['account']}{name}{mark}")
    if page < total_pages:
        lines.append(f"下一页请发「用户列表 {page + 1}」")
    return "\n".join(lines)


def status_report():
    counts = {row["status"]: row["n"] for row in db_rows("SELECT status, COUNT(*) AS n FROM users GROUP BY status")}
    uptime = int(time.time()) - APP_START_TIME
    db_size = sum(os.path.getsize(p) for p in (DB_PATH, DB_PATH + "-wal") if os.path.exists(p))
    return "\n".join(
        [
            "[状态] 运行情况:",
            f"账号: 正式{counts.get('active', 0)}，待审核{counts.get('pending', 0)}，封禁{counts.get('banned', 0)}",
            f"在线: {len(online_accounts())}人，已运行{uptime // 3600}小时{uptime % 3600 // 60}分",
            f"聊天记录{db_value('SELECT COUNT(*) FROM chat_history')}条，"
            f"图片{db_value('SELECT COUNT(*) FROM images')}张，"
            f"网盘{db_value('SELECT COUNT(*) FROM files')}个文件，"
            f"共{format_size(db_value('SELECT COALESCE(SUM(size), 0) FROM files'))}",
            f"数据库文件: {format_size(db_size)}",
        ]
    )


def handle_account_command(command, account, sender_qq):
    user = get_user(account)
    if not user:
        return f"[账号] 找不到账号 {account}。"
    status = user["status"]

    if command == "通过":
        if status != "pending":
            return f"[审核] 账号 {account} 不在待审核状态。"
        update_user(account, "status", "active")
        return f"[审核] 账号 {account} 已通过，可以登录了。"

    if command == "拒绝" and status != "pending":
        return f"[审核] 账号 {account} 已是正式账号，如需删除请发「删号 {account}」。"

    if command in ("拒绝", "删号"):
        db_run("DELETE FROM users WHERE account = ?", (account,))
        online_sessions.pop(account, None)
        return f"[账号] {account} 已删除，名额已释放。"

    if command == "封禁":
        if status == "banned":
            return f"[账号] {account} 已经是封禁状态。"
        update_user(account, "status", "banned")
        online_sessions.pop(account, None)
        return f"[账号] {account} 已封禁，账号名和注册IP都不会释放。"

    if command == "解封":
        if status != "banned":
            return f"[账号] {account} 没有被封禁。"
        update_user(account, "status", "active")
        return f"[账号] {account} 已解封。"

    if status == "pending":
        return f"[账号] {account} 还在待审核，不需要重置密码。"
    new_password = secrets.token_urlsafe(6)
    if not send_private(sender_qq, f"[WapChat] 账号 {account} 的新密码: {new_password}"):
        return "[账号] 私聊发送失败，密码没有改动。请先加机器人为好友再试。"
    update_user(account, "password", hash_password(new_password))
    login_failures.pop(account, None)
    return f"[账号] {account} 的密码已重置，新密码已私聊发给你。"


def handle_admin_command(data):
    segments = data["message"]
    if not segments or any(seg["type"] != "text" for seg in segments):
        return False

    match = ADMIN_COMMAND_RE.match("".join(seg["data"]["text"] for seg in segments).strip())
    if not match:
        return False
    command, arg = match.group(1), (match.group(2) or "").strip()
    if command in NO_ARG_COMMANDS and arg:
        return False
    if command not in NO_ARG_COMMANDS | FREE_ARG_COMMANDS and not ACCOUNT_RE.match(arg):
        return False
    if command == "删文件" and not arg:
        return False
    if not is_group_manager(data):
        return False

    if command == "帮助":
        reply = ADMIN_HELP
    elif command == "待审核":
        reply = list_pending()
    elif command == "用户列表":
        reply = list_users(arg)
    elif command == "状态":
        reply = status_report()
    elif command == "删文件":
        deleted = db_run("DELETE FROM files WHERE filename = ?", (arg,))
        reply = f"[网盘] 已删除{deleted}个名为 {arg} 的文件。" if deleted else f"[网盘] 找不到名为 {arg} 的文件。"
    else:
        reply = handle_account_command(command, arg, str(data["sender"]["user_id"]))

    bot_say(reply)
    return True
