import hashlib
import hmac
import html
import json
import os
import re
import urllib.parse

import requests
from flask import jsonify, request

from accounts import handle_admin_command
from common import (
    APP_START_TIME,
    QQ_FACES,
    TARGET_GROUP_ID,
    add_chat_message,
    chat_history,
    db_row,
    db_run,
    db_value,
    file_tag,
    filter_emoji,
    image_link,
    save_image,
    sign_url,
    to_jpeg,
)
from qq import clean_qq_name, get_qq_name, name_to_qq_cache, onebot, qq_name_cache
from sending import highlight_mentions

WEBHOOK_SECRET_TOKEN = os.environ["WEBHOOK_TOKEN"]
RECALLED_TEXT = "[消息已撤回]"
RECALLED_HTML = f'<span class="muted"><i>{RECALLED_TEXT}</i></span>'
SIMPLE_SEGMENTS = {
    "record": "[语音]",
    "video": "[视频]",
    "forward": "[聊天记录]",
    "poke": "[戳了戳]",
    "flashtransfer": "[闪传文件]",
}
RPS_NAMES = {"1": "布", "2": "剪刀", "3": "石头"}


def format_duration(seconds):
    days, rest = divmod(-(-seconds // 60), 1440)
    hours, minutes = divmod(rest, 60)
    parts = [f"{days}天" if days else "", f"{hours}小时" if hours else "", f"{minutes}分钟" if minutes else ""]
    return "".join(parts)


def receive_qq_msg():
    if not hmac.compare_digest(request.args.get("token", "").encode(), WEBHOOK_SECRET_TOKEN.encode()):
        print(f"[安全拦截] 拦截未授权的 Webhook 请求，来源IP: {request.remote_addr}")
        return jsonify({"status": "failed", "msg": "Unauthorized"}), 403

    data = request.get_json(silent=True) or {}
    if data.get("group_id") == TARGET_GROUP_ID:
        if data.get("message_type") == "group":
            handle_group_message(data)
        elif data.get("post_type") == "notice":
            handle_notice(data)
    return jsonify({"status": "ok"})


def image_text(url, label="[图片]"):
    if not url:
        return label
    img_id = hashlib.md5(url.encode("utf-8")).hexdigest()[:16]
    if db_value("SELECT 1 FROM images WHERE id = ?", (img_id,)) is None:
        try:
            resp = requests.get(url, timeout=5)
            resp.raise_for_status()
            save_image(img_id, to_jpeg(resp.content, 240, 100000, 70))
        except Exception as e:
            print(f"[收消息] 保存群图片失败: {e}")
            return label
    return f"{label} {{IMG:{img_id}}}"


def strip_brackets(text):
    return str(text or "").replace("[", "").replace("]", "").strip()


def market_face_text(seg):
    name = strip_brackets(seg.get("summary"))
    return image_text(seg.get("url"), f"[动画表情: {name}]" if name else "[动画表情]")


def result_text(label, result, names):
    name = names.get(str(result))
    return f"[{label}: {name}]" if name else f"[{label}]"


def face_text(seg):
    face_id = str(seg.get("id", ""))
    if not face_id.isdigit():
        return "[表情]"
    return f"[{QQ_FACES.get(int(face_id), f'表情{face_id}')}]"


def card_text(raw):
    try:
        prompt = str(json.loads(raw or "{}").get("prompt", ""))
    except (ValueError, AttributeError):
        prompt = ""
    match = re.match(r"\s*\[([^\]]*)\]\s*(.*)", prompt, flags=re.DOTALL)
    label, title = (match.group(1), match.group(2)) if match else ("", prompt)
    label, title = strip_brackets(label) or "卡片", strip_brackets(title)
    return f"[{label}: {title}]" if title else f"[{label}]"


def segment_text(seg_type, seg):
    if seg_type == "text":
        return seg["text"]
    if seg_type == "image":
        return market_face_text(seg) if seg.get("emoji_id") else image_text(seg.get("url"))
    if seg_type == "face":
        return face_text(seg)
    if seg_type == "json":
        return card_text(seg.get("data"))
    if seg_type == "dice":
        return result_text("骰子", seg.get("result"), {str(n): str(n) for n in range(1, 7)})
    if seg_type == "rps":
        return result_text("猜拳", seg.get("result"), RPS_NAMES)
    if seg_type == "markdown":
        content = str(seg.get("content") or "").strip()
        return content or "[Markdown 消息]"
    if seg_type == "onlinefile":
        label = "在线文件夹" if seg.get("isDir") else "在线文件"
        name = strip_brackets(seg.get("fileName"))
        return f"[{label}: {name}]" if name else f"[{label}]"
    if seg_type == "at":
        if str(seg.get("qq")) == "all":
            return "[@全体成员] "
        return f"[@{get_qq_name(seg.get('qq'))}] "
    return SIMPLE_SEGMENTS.get(seg_type, "")


def quote_segment_text(seg_type, seg):
    # 引用里不下载图片，只给文字提示
    if seg_type == "image":
        name = strip_brackets(seg.get("summary")) if seg.get("emoji_id") else ""
        return f"[动画表情: {name}]" if name else ("[动画表情]" if seg.get("emoji_id") else "[图片]")
    if seg_type == "reply":
        return ""
    return segment_text(seg_type, seg)


def quoted_message(msg_id):
    # 先查本地聊天记录 (网页发出的和网站收到的都在里面)，没有再问 QQ
    try:
        local = db_row("SELECT pure_sender, pure_text FROM chat_history WHERE qq_msg_id = ?", (int(msg_id),))
    except ValueError:
        local = None
    if local and local["pure_text"]:
        return local["pure_sender"] or "某人", re.sub(r"\s*\{IMG:[0-9a-f]+\}", "", local["pure_text"])
    orig = onebot("get_msg", {"message_id": msg_id}, timeout=1.5)
    sender_qq = orig.get("sender", {}).get("user_id")
    text = "".join(quote_segment_text(seg["type"], seg["data"]) for seg in orig.get("message", []))
    return (get_qq_name(sender_qq) if sender_qq else "某人"), filter_emoji(text)


def reply_quote(msg_id):
    reply_sender = "某人"
    reply_text = ""
    if msg_id:
        try:
            reply_sender, reply_text = quoted_message(msg_id)
            reply_text = reply_text.replace("\n", " ").replace("\r", "").strip()
            if len(reply_text) > 18:
                reply_text = reply_text[:18] + "..."
        except Exception as e:
            print(f"[收消息] 提取回复内容失败: {e}")
    if not reply_text:
        return '<span class="reply-text">[回复]</span><br/>'
    return f'<span class="reply-text">[回复 @{html.escape(reply_sender)}: {html.escape(reply_text)}]</span><br/>'


def handle_group_message(data):
    if handle_admin_command(data):
        return

    sender = data["sender"]
    sender_name = clean_qq_name(sender.get("card") or sender.get("nickname")) or "某人"
    name_to_qq_cache[sender_name] = str(sender["user_id"])
    # 每条消息都带着发言人当前的群名片，顺手更新，改名片后不用等重启
    qq_name_cache[str(sender["user_id"])] = sender_name

    raw_msg = ""
    reply_html = ""
    face_name = None
    for segment in data["message"]:
        seg_type, seg = segment["type"], segment["data"]
        if seg_type == "reply":
            reply_html = reply_quote(seg.get("id"))
        elif not (seg_type == "text" and face_name and seg["text"].strip() == face_name):
            raw_msg += segment_text(seg_type, seg)
        # 有的客户端发商城表情时会再跟一段同名文字，跳过免得重复
        face_name = str(seg.get("summary") or "").strip() if seg_type == "image" and seg.get("emoji_id") else None

    raw_msg = filter_emoji(raw_msg)
    if not raw_msg.strip():
        return

    safe_text = html.escape(raw_msg).replace("\n", "<br/>")
    safe_text = re.sub(r"\{IMG:([0-9a-f]+)\}", lambda m: image_link(m.group(1)), safe_text)
    safe_text = highlight_mentions(safe_text)
    print(f"[收消息] {sender_name}: {raw_msg}")
    add_chat_message(
        "QQ群",
        f"{reply_html}{html.escape(sender_name)}: {safe_text}",
        sender_name,
        raw_msg,
        qq_msg_id=data.get("message_id"),
    )


def handle_notice(data):
    if data["time"] <= APP_START_TIME:
        return
    if data.get("notice_type") == "group_upload":
        handle_group_upload(data)
        return

    text = recall_notice(data) if data.get("notice_type") == "group_recall" else notice_text(data)
    if text:
        print(f"[系统事件] {text}")
        add_chat_message("系统", f'<span class="system">{html.escape(text)}</span>', "", text)


def notice_text(data):
    kind = (data.get("notice_type"), data.get("sub_type"))

    def name(key):
        return get_qq_name(data.get(key, ""))

    if kind == ("notify", "poke"):
        return f"{name('user_id')} 戳了戳 {name('target_id')}"
    if kind[0] == "group_increase":
        return f"{name('user_id')} 加入了群聊"
    if kind == ("group_decrease", "leave"):
        return f"{name('user_id')} 退出了群聊"
    if kind in (("group_decrease", "kick"), ("group_decrease", "kick_me")):
        return f"{name('user_id')} 被 {name('operator_id')} 移出了群聊"
    whole_group = str(data.get("user_id")) == "0"
    if kind == ("group_ban", "ban"):
        if whole_group:
            return f"{name('operator_id')} 开启了全员禁言"
        return f"{name('user_id')} 被禁言{format_duration(data.get('duration', 0))}"
    if kind == ("group_ban", "lift_ban"):
        if whole_group:
            return f"{name('operator_id')} 关闭了全员禁言"
        return f"{name('user_id')} 被解除禁言"
    if kind == ("essence", "add"):
        if str(data.get("operator_id", "0")) == "0":
            return f"{name('sender_id')} 的消息被设为精华"
        return f"{name('operator_id')} 把 {name('sender_id')} 的消息设为精华"
    if kind == ("group_admin", "set"):
        return f"{name('user_id')} 成为群管理员"
    if kind == ("group_admin", "unset"):
        return f"{name('user_id')} 被取消群管理员"
    return None


def recall_notice(data):
    qq_msg_id = data["message_id"]
    original_text = db_value("SELECT pure_text FROM chat_history WHERE qq_msg_id = ?", (qq_msg_id,))
    if original_text is None or original_text == RECALLED_TEXT:
        return None

    for m in chat_history:
        if m["qq_msg_id"] == qq_msg_id:
            m["text"] = RECALLED_HTML
            m["pure_text"] = RECALLED_TEXT
    db_run(
        "UPDATE chat_history SET text = ?, pure_text = ? WHERE qq_msg_id = ?",
        (RECALLED_HTML, RECALLED_TEXT, qq_msg_id),
    )
    return f"{get_qq_name(data.get('operator_id', ''))} 撤回了一条消息"


def handle_group_upload(data):
    user_qq = str(data.get("user_id", ""))
    if user_qq == str(data["self_id"]):
        return

    user_name = get_qq_name(user_qq)
    file_info = data.get("file") or {}
    file_name = file_info.get("name", "未知文件")
    file_url = file_info.get("url", "")
    if not file_url and file_info.get("id"):
        try:
            payload = {"group_id": TARGET_GROUP_ID, "file_id": file_info["id"], "busid": file_info.get("busid", "")}
            file_url = onebot("get_group_file_url", payload, timeout=2).get("url", "")
        except Exception as e:
            print(f"[收消息] 获取群文件下载链接失败: {e}")

    if file_url:
        query = f"url={urllib.parse.quote(file_url, safe='')}&amp;sig={sign_url(file_url)}"
        link = f'<a href="/qqfile/{urllib.parse.quote(file_name, safe="")}?{query}">[下载]</a>'
    else:
        link = '<span class="muted">(无法获取下载链接)</span>'
    add_chat_message(
        "QQ群", f"{html.escape(user_name)}: {file_tag(file_name)} {link}", user_name, f"[文件: {file_name}]"
    )
