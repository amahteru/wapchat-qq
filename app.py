import base64
import datetime
import functools
import hashlib
import hmac
import mimetypes
import os
import re
import time
import urllib.parse
import uuid

import requests
from flask import (
    Flask,
    Response,
    flash,
    get_flashed_messages,
    make_response,
    redirect,
    render_template,
    request,
    session,
    stream_with_context,
    url_for,
)
from flask_compress import Compress
from werkzeug.exceptions import RequestEntityTooLarge

from accounts import get_active_account, get_real_ip, get_user, nickname, process_login_form, set_nickname
from common import (
    KAOMOJI_LIST,
    LIMITS,
    MAX_UPLOAD_MB,
    SECRET_KEY,
    TARGET_GROUP_ID,
    TZ_UTC8,
    add_chat_message,
    chat_history,
    cleanup_old_files,
    db_row,
    db_rows,
    db_run,
    db_value,
    file_tag,
    format_size,
    image_link,
    mark_online,
    online_accounts,
    paginate,
    save_image,
    search_query,
    sign_url,
    to_jpeg_b64,
)
from location import get_ip_location
from qq import onebot, send_group, text_seg
from sending import qq_header, send_web_message, web_header
from webhook import receive_qq_msg

MESSAGES_PER_PAGE = 10
FILES_PER_PAGE = 20
EMOJIS_PER_PAGE = 30
OLD_PHONE_TYPES = {
    ".jar": "application/java-archive",
    ".jad": "text/vnd.sun.j2me.app-descriptor",
    ".sis": "application/vnd.symbian.install",
    ".sisx": "x-epoc/x-sisx-app",
    ".amr": "audio/amr",
    ".3gp": "video/3gpp",
    ".mid": "audio/midi",
    ".mp3": "audio/mpeg",
    ".txt": "text/plain",
}

app = Flask(__name__)
app.secret_key = SECRET_KEY
app.permanent_session_lifetime = datetime.timedelta(days=30)
app.config.update(
    MAX_CONTENT_LENGTH=MAX_UPLOAD_MB * 1024 * 1024,
    SESSION_COOKIE_SAMESITE="Lax",
    COMPRESS_ALGORITHM="gzip",
    COMPRESS_MIN_SIZE=100,
    COMPRESS_MIMETYPES=["text/html"],
)
Compress(app)
app.add_url_rule("/webhook", view_func=receive_qq_msg, methods=["POST"])


@app.errorhandler(RequestEntityTooLarge)
def too_large(error):
    return back_to_upload(f"文件不能超过{MAX_UPLOAD_MB}MB。")


@app.after_request
def no_cache(response):
    if response.mimetype in ("text/html", "text/vnd.wap.wml"):
        response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "Thu, 01 Jan 1970 00:00:00 GMT"
    return response


@app.context_processor
def inject_globals():
    return {"theme": request.cookies.get("theme", "light"), "limits": LIMITS}


def login_required(view_or_endpoint):
    login_endpoint = view_or_endpoint if isinstance(view_or_endpoint, str) else "login_page"

    def decorate(view):
        @functools.wraps(view)
        def wrapper(*args, **kwargs):
            account = get_active_account()
            if not account:
                return redirect(url_for(login_endpoint))
            return view(account, *args, **kwargs)

        return wrapper

    return decorate if isinstance(view_or_endpoint, str) else decorate(view_or_endpoint)


def take_notice():
    return next(iter(get_flashed_messages()), None)


def send_and_redirect(account, message):
    session.pop("draft", None)
    notice = send_web_message(account, message)
    if notice:
        flash(notice)
        session["draft"] = message
    return redirect(url_for("index"))


def back_to_upload(message):
    flash(message)
    return redirect(url_for("upload_page"))


def error_page(message, status):
    return render_template("error.html", message=message), status


def wml_response(content):
    resp = make_response(content)
    resp.headers["Content-Type"] = "text/vnd.wap.wml; charset=utf-8"
    return resp


def login_view(self_endpoint, home_endpoint, render):
    if request.method == "POST":
        logged_in, error, success = process_login_form()
        if logged_in:
            return redirect(url_for(home_endpoint))
        flash(error or success, "error" if error else "success")
        return redirect(url_for(self_endpoint))
    if get_active_account():
        return redirect(url_for(home_endpoint))
    notices = dict(get_flashed_messages(with_categories=True))
    return render(error=notices.get("error"), success=notices.get("success"))


def logout_to(endpoint):
    session.pop("account", None)
    return redirect(url_for(endpoint))


def file_link(file_id, name):
    return f"/download/{file_id}/{urllib.parse.quote(name, safe='')}"


def download_headers(name):
    ext = os.path.splitext(name)[1].lower()
    ascii_name = name.encode("ascii", "replace").decode().replace("?", "_").replace('"', "_")
    return {
        "Content-Type": OLD_PHONE_TYPES.get(ext) or mimetypes.guess_type(name)[0] or "application/octet-stream",
        "Content-Disposition": f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{urllib.parse.quote(name)}",
    }


@app.route("/", methods=["GET", "POST"])
@login_required
def index(account):
    if request.method == "POST":
        return send_and_redirect(account, request.form.get("message", ""))

    mark_online(account)
    draft = session.pop("draft", "")
    reply_id = request.args.get("reply", type=int)
    target = next((m for m in chat_history if m["id"] == reply_id), None)
    if target:
        draft = f"[回复:{target['id']}] [@{target['pure_sender']}] "
    elif request.args.get("at"):
        draft = f"[@{request.args['at']}] "

    return render_template(
        "chat.html",
        history=chat_history[-MESSAGES_PER_PAGE:],
        online_count=len(online_accounts()),
        draft=draft,
        notice=take_notice(),
    )


@app.route("/login", methods=["GET", "POST"])
def login_page():
    return login_view("login_page", "index", lambda **notices: render_template("login.html", **notices))


@app.route("/logout")
def logout():
    return logout_to("login_page")


@app.route("/menu")
@login_required
def menu_page(account):
    return render_template("menu.html")


@app.route("/toggle_theme")
def toggle_theme():
    new_theme = "dark" if request.cookies.get("theme", "light") == "light" else "light"
    referrer = urllib.parse.urlsplit(request.referrer or "")
    next_url = url_for("index")
    if referrer.netloc == request.host:
        next_url = "/" + referrer.path.lstrip("/\\") + (f"?{referrer.query}" if referrer.query else "")

    resp = make_response(redirect(next_url))
    resp.set_cookie("theme", new_theme, max_age=31536000)
    return resp


@app.route("/history")
@login_required
def view_history(account):
    q = request.args.get("q", "").strip()
    where, params = search_query(q, "pure_text", "pure_sender")
    total = db_value(f"SELECT COUNT(*) FROM chat_history {where}", params)
    page, total_pages, skip = paginate(total, MESSAGES_PER_PAGE)
    messages = db_rows(
        f"SELECT * FROM chat_history {where} ORDER BY id DESC LIMIT ? OFFSET ?", (*params, MESSAGES_PER_PAGE, skip)
    )
    return render_template("history.html", messages=messages, page=page, total_pages=total_pages, q=q)


@app.route("/online")
@login_required
def view_online_users(account):
    users = []
    for acc in online_accounts():
        user = get_user(acc)
        if user:
            users.append({"account": acc, "nickname": user["nickname"], "is_me": acc == account})
    users.sort(key=lambda u: (not u["is_me"], u["account"]))
    return render_template("online.html", users=users)


@app.route("/emojis", methods=["GET", "POST"])
@login_required
def view_emojis(account):
    if request.method == "POST":
        message = request.form.get("message", "")
        if "add" in request.form:
            session["draft"] = message + request.form["add"]
            return redirect(url_for("view_emojis", page=request.args.get("page", 1, type=int)))
        return send_and_redirect(account, message)

    page, total_pages, skip = paginate(len(KAOMOJI_LIST), EMOJIS_PER_PAGE)
    return render_template(
        "emojis.html",
        emojis=KAOMOJI_LIST[skip : skip + EMOJIS_PER_PAGE],
        page=page,
        total_pages=total_pages,
        draft=session.get("draft", ""),
        notice=take_notice(),
    )


@app.route("/rename", methods=["GET", "POST"])
@login_required
def rename_page(account):
    if request.method == "POST":
        new_name, error = set_nickname(account, request.form.get("new_name", ""))
        if error:
            flash(error)
            return redirect(url_for("rename_page"))
        flash(f"昵称已改为 {new_name}。")
        return redirect(url_for("index"))

    return render_template("rename.html", saved_username=nickname(account), notice=take_notice())


@app.route("/upload")
@login_required
def upload_page(account):
    return render_template("upload.html", notice=take_notice())


@app.route("/upload/image", methods=["POST"])
@login_required
def upload_image(account):
    file = request.files.get("image")
    if not file or not file.filename:
        return back_to_upload("没有选择图片。")

    try:
        image_bytes = file.read()
        qq_image = to_jpeg_b64(image_bytes, 800, 800, 80)
        web_image = to_jpeg_b64(image_bytes, 240, 100000, 70)
        username = nickname(account)
        location = get_ip_location(get_real_ip())

        qq_msg_id = send_group(
            [
                text_seg(f"{qq_header(location, username)}\n"),
                {"type": "image", "data": {"file": f"base64://{qq_image}"}},
            ],
            timeout=8,
        )
        img_id = hashlib.md5(web_image.encode("utf-8")).hexdigest()[:16]
        save_image(img_id, web_image)
        add_chat_message(
            "网页",
            f"{web_header(location, username)}[图片] {image_link(img_id)}",
            username,
            "[图片]",
            qq_msg_id=qq_msg_id,
        )
    except Exception as e:
        print(f"[上传] 图片发送失败: {e}")
        return back_to_upload("图片发送失败，请稍后再试。")

    flash("图片已发送。")
    return redirect(url_for("index"))


@app.route("/upload/file", methods=["POST"])
@login_required
def upload_file(account):
    file = request.files.get("file")
    if not file or not file.filename:
        return back_to_upload("没有选择文件。")
    filename = file.filename
    file_bytes = file.read()
    if not file_bytes:
        return back_to_upload("不能发送空文件。")

    try:
        username = nickname(account)
        location = get_ip_location(get_real_ip())
        resp = onebot(
            "upload_group_file",
            {
                "group_id": TARGET_GROUP_ID,
                "file": "base64://" + base64.b64encode(file_bytes).decode(),
                "name": filename,
            },
            timeout=60,
        )
        if resp.get("status") != "ok":
            raise RuntimeError(resp.get("wording") or resp.get("message") or "机器人返回失败")

        file_id = str(uuid.uuid4())
        db_run(
            "INSERT INTO files (id, filename, data, size, uploader, time) VALUES (?, ?, ?, ?, ?, ?)",
            (file_id, filename, file_bytes, len(file_bytes), username, time.time()),
        )
        cleanup_old_files()

        qq_msg_id = send_group([text_seg(f"{qq_header(location, username)} [文件: {filename}]")], timeout=3)
        add_chat_message(
            "网页",
            f'{web_header(location, username)}{file_tag(filename)} <a href="{file_link(file_id, filename)}">[下载]</a>',
            username,
            f"[文件: {filename}]",
            qq_msg_id=qq_msg_id,
        )
    except Exception as e:
        print(f"[上传] 文件发送失败: {e}")
        return back_to_upload("文件发送失败，请稍后再试。")

    flash("文件已发送。")
    return redirect(url_for("index"))


@app.route("/drive")
@login_required
def view_drive(account):
    q = request.args.get("q", "").strip()
    where, params = search_query(q, "filename", "uploader")
    page, total_pages, skip = paginate(db_value(f"SELECT COUNT(*) FROM files {where}", params), FILES_PER_PAGE)
    files = [
        {
            "link": file_link(f["id"], f["filename"]),
            "filename": f["filename"],
            "uploader": f["uploader"],
            "size": format_size(f["size"]),
            "upload_time": datetime.datetime.fromtimestamp(f["time"], tz=TZ_UTC8).strftime("%Y-%m-%d %H:%M"),
        }
        for f in db_rows(
            f"SELECT id, filename, size, uploader, time FROM files {where} ORDER BY time DESC LIMIT ? OFFSET ?",
            (*params, FILES_PER_PAGE, skip),
        )
    ]
    return render_template("drive.html", files=files, page=page, total_pages=total_pages, q=q)


@app.route("/image/<img_id>")
@login_required
def view_image(account, img_id):
    data = db_value("SELECT data FROM images WHERE id = ?", (img_id,))
    if not data:
        return error_page("图片已被清理或不存在。", 404)
    return Response(base64.b64decode(data), mimetype="image/jpeg")


@app.route("/download/<file_id>/<path:filename>")
@login_required
def download_web_file(account, file_id, filename):
    row = db_row("SELECT filename, data FROM files WHERE id = ?", (file_id,))
    if not row:
        return error_page("文件已被清理或不存在。", 404)
    return Response(row["data"], headers=download_headers(row["filename"]))


@app.route("/qqfile/<path:file_name>")
@login_required
def download_qq_file(account, file_name):
    file_url = request.args.get("url")
    if not file_url:
        return error_page("下载链接无效。", 400)
    if not hmac.compare_digest(request.args.get("sig", "").encode(), sign_url(file_url).encode()):
        return error_page("下载链接无效或已过期。", 403)

    try:
        req = requests.get(
            file_url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}, stream=True, timeout=10
        )
        if req.status_code != 200:
            return error_page("下载失败，文件可能已过期。", 502)
        headers = download_headers(file_name)
        if "Content-Length" in req.headers:
            headers["Content-Length"] = req.headers["Content-Length"]
        return Response(stream_with_context(req.iter_content(chunk_size=1024 * 512)), headers=headers)
    except Exception as e:
        print(f"[下载] 中转QQ文件失败: {e}")
        return error_page("下载失败，链接可能已失效。", 502)


@app.route("/wml", methods=["GET", "POST"])
def wml_index_no_slash():
    return redirect(url_for("wml_index"))


@app.route("/wml/", methods=["GET", "POST"])
@login_required("wml_login_page")
def wml_index(account):
    notice = take_notice()
    if request.method == "POST":
        notice = send_web_message(account, request.form.get("message", ""))

    mark_online(account)
    history = [
        {**m, "wml_text": re.sub(r"</?span[^>]*>", "", m["text"]).replace("$", "$$")}
        for m in reversed(chat_history[-MESSAGES_PER_PAGE:])
    ]
    return wml_response(
        render_template(
            "wml_chat.xml",
            history=history,
            saved_username=nickname(account).replace("$", "$$"),
            online_count=len(online_accounts()),
            notice=notice,
        )
    )


@app.route("/wml/login", methods=["GET", "POST"])
def wml_login_page():
    return login_view(
        "wml_login_page", "wml_index", lambda **notices: wml_response(render_template("wml_login.xml", **notices))
    )


@app.route("/wml/logout")
def wml_logout():
    return logout_to("wml_login_page")


@app.route("/wml/rename", methods=["POST"])
@login_required("wml_login_page")
def wml_rename(account):
    _, error = set_nickname(account, request.form.get("new_name", ""))
    if error:
        flash(error)
    return redirect(url_for("wml_index"))
