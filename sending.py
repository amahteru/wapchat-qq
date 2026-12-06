import html
import re
import time

from accounts import get_real_ip, nickname
from common import MAX_MSG_LENGTH, LimitedDict, add_chat_message, chat_history, filter_emoji, has_banned_word
from location import get_ip_location
from qq import get_qq_by_name, send_group, text_seg

COOLDOWN_SECONDS = 5
GLOBAL_COOLDOWN = 2
REPLY_RE = re.compile(r"\[回复:(\d+)\]\s*")
MENTION_RE = r"\[@([^\]]+)\]|(?<![\w.-])@([\w一-龥·_-]+)"

global_last_send_time = 0
last_send_time = LimitedDict(1000)
last_message = LimitedDict(1000)


def qq_header(location, username):
    return f"[{location} - {username}]"


def web_header(location, username):
    return f"[网页-{html.escape(location)}]{html.escape(username)}: "


def web_author(account):
    return nickname(account), get_ip_location(get_real_ip())


def add_web_message(username, location, body, pure_text, qq_msg_id, reply_html=""):
    add_chat_message(
        "网页", f"{reply_html}{web_header(location, username)}{body}", username, pure_text, qq_msg_id=qq_msg_id
    )


def highlight_mentions(safe_text):
    return re.sub(MENTION_RE, lambda m: f'<span class="action-reply">{m.group(0)}</span>', safe_text)


def check_message(account, msg_text, now):
    if len(msg_text) > MAX_MSG_LENGTH:
        return f"消息过长，最多{MAX_MSG_LENGTH}字。"
    if has_banned_word(msg_text):
        return "消息包含违规词。"
    if msg_text == last_message.get(account, ""):
        return "请勿重复发送相同内容。"
    if now - last_send_time.get(account, 0) < COOLDOWN_SECONDS:
        return f"发送太快，请{COOLDOWN_SECONDS}秒后再试。"
    if now - global_last_send_time < GLOBAL_COOLDOWN:
        return "当前发送人数过多，请稍后再试。"
    return None


def mention_segments(text):
    segments = []
    pos = 0
    buf = ""
    for match in re.finditer(MENTION_RE, text):
        qq_uid = get_qq_by_name(match.group(1) or match.group(2))
        buf += text[pos : match.start()]
        pos = match.end()
        if not qq_uid:
            buf += match.group(0)
            continue
        segments += [text_seg(buf), {"type": "at", "data": {"qq": qq_uid}}, text_seg(" ")]
        buf = ""
    segments.append(text_seg(buf + text[pos:]))
    return segments


def send_web_message(account, raw_text):
    global global_last_send_time

    msg_text = filter_emoji(raw_text.strip())
    if not msg_text:
        return None
    reply_match = REPLY_RE.match(msg_text)
    clean_text = msg_text[reply_match.end() :] if reply_match else msg_text
    if not clean_text:
        return "回复内容不能为空。"

    username, location = web_author(account)
    client_ip = get_real_ip()
    now = time.time()
    error = check_message(account, msg_text, now)
    if error:
        print(f"[安全拦截] IP:{client_ip} 账号:{account}({username}) 尝试发送: {msg_text} -> 原因: {error}")
        return error

    last_send_time[account] = now
    last_message[account] = msg_text
    global_last_send_time = now

    reply_prefix_qq = ""
    reply_prefix_web = ""
    reply_segments = []
    if reply_match:
        target = next((m for m in chat_history if m["id"] == int(reply_match.group(1))), None)
        if target:
            t_sender = target["pure_sender"]
            t_text = target["pure_text"][:15] + ("..." if len(target["pure_text"]) > 15 else "")
            if target["qq_msg_id"]:
                reply_segments = [{"type": "reply", "data": {"id": str(target["qq_msg_id"])}}]
            else:
                reply_prefix_qq = f"[回复 @{t_sender}: {t_text}]\n"
            reply_prefix_web = (
                f'<span class="reply-text">[回复 @{html.escape(t_sender)}: {html.escape(t_text)}]</span><br/>'
            )

    segments = reply_segments + [text_seg(f"{reply_prefix_qq}{qq_header(location, username)} ")]
    segments += mention_segments(clean_text)
    segments = [seg for seg in segments if seg["type"] != "text" or seg["data"]["text"]]

    try:
        qq_msg_id = send_group(segments, timeout=3)
    except Exception as e:
        print(f"[发送] 发送到QQ失败: {e}")
        return "连接 QQ 机器人失败，请稍后再试。"

    safe_text = highlight_mentions(html.escape(clean_text).replace("\n", "<br/>"))
    add_web_message(username, location, safe_text, clean_text, qq_msg_id, reply_html=reply_prefix_web)
    return None
