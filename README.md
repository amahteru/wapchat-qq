# WAPChat QQ (老手机 WAP 版 QQ 中转站)

这是一个为诺基亚 (Nokia)、索爱 (Sony Ericsson) 等支持 WAP/XHTML Mobile 1.0 的老手机设计的 QQ 网页版中转服务端。
通过部署本项目，你可以让老手机重新连上现代的 QQ 群，实现文字聊天、看图、发图、发表情，甚至群网盘文件的互通。

![Python](https://img.shields.io/badge/Python-Flask-3776AB?logo=python&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-2496ED?logo=docker&logoColor=white)
![SQLite](https://img.shields.io/badge/SQLite-003B57?logo=sqlite&logoColor=white)

## 功能

- **双端架构**：一套系统同时提供两种不同的访问体验
  - **XHTML 端** (访问 `/`)：XHTML MP 1.0 页面，面向支持 XHTML 的老手机浏览器（如诺基亚 S60、Opera Mini、UC 浏览器），包含夜间模式、图片/文件上传、颜文字等功能。页面不使用 JavaScript，所有操作都是普通链接和表单，不支持脚本的浏览器也能完整使用；新消息点 [刷新] 查看。
  - **WML 端** (访问 `/wml/`)：WML 1.1 页面，面向只支持 WML 的更老机型（如诺基亚 S40、索爱）。访问 `/wml/` 一律返回 WML 页面，不做自动跳转。
- **消息转写**：QQ 群里的图片缩小到 240px 宽，点 [查看] 打开；群文件给出 [下载] 链接；表情、语音、视频、卡片等转成文字提示，老手机也能看懂。
- **IP 属地**：用离线库 [ip2region](https://github.com/lionsoul2014/ip2region) 查询，构建镜像时自动下载最新数据。和主流平台一样，国内只显示到省 (如 `江苏`、`香港`)，国外只显示国家 (如 `美国`)。访客 IP 取自 Cloudflare 转发的 `CF-Connecting-IP` 头，没有这个头时用连接来源 IP。
- **本地存储**：聊天记录、账号、图片和网盘文件都存在容器内的一个 SQLite 数据库文件里，不依赖任何外部数据库。
- **QQ 群内审批**：新用户注册时填写申请理由，机器人在群里通知，群主或管理员直接在 QQ 里回复即可放行，无需任何管理密码或后台网站。

## 架构

- **Web 后端**：Python (Flask)
- **机器人底层**：官方 Linux QQ + NapCatQQ (基于 OneBot11 协议，构建镜像时从 `vendor/release/` 安装)
- **数据库**：SQLite (容器内 `/data/wapchat.db`)

## 结构

```text
├── app.py                    # 入口：Flask 应用配置与全部网页路由
├── common.py                 # 公共部分：数据库、聊天记录、图片、敏感词等
├── qq.py                     # 与 NapCat 机器人通信、查询群成员昵称
├── accounts.py               # 登录注册、昵称、群内审批指令
├── location.py               # IP 属地 (离线库 ip2region，只显示到省/国家)
├── sending.py                # 网页用户发言：拦截检查并转发到 QQ 群
├── webhook.py                # 接收 QQ 群消息与通知并转写成网页消息
├── templates/                # 页面模板 (base.html 为公共骨架，_macros.html 为共用片段)
├── Dockerfile                # 容器构建配置 (安装 QQ 与 NapCatQQ 机器人)
├── vendor/release/           # QQ 安装包、NapCat.Shell.zip 和 install.sh (不进仓库，部署前自备)
├── start.sh                  # 容器启动脚本 (生成机器人配置并启动服务)
├── requirements.txt          # Python 依赖清单
├── favicon.ico               # 网站图标 (16×16 和 32×32，256 色)
├── face_config.json          # 原生 QQ 小黄脸表情映射库
├── country_zh.json           # 国家代码到中文国名的对照表 (来自 Unicode CLDR)
├── all_output_result_kmj.txt # 颜文字符号库
├── sensitive_words.txt       # 违禁词/敏感词拦截库
├── LICENSE                   # 开源协议
└── README.md                 # 部署教程与说明文档 (本文档)
```

## 部署

本项目是一个 Docker 镜像，任何能运行 Docker 的平台或服务器都可以部署。

### 1. 准备工作

1. **QQ 小号**：准备一个用来挂机做机器人的 QQ 小号，并把它拉进要互通的群。
2. **QQ 与 NapCat**：NapCat 上游已于 2026 年 11 月停止维护，官方安装脚本和发布包均已删除，所以构建镜像前要自备 `vendor/release/` 目录，放入：
   - `linuxqq_<版本>_<架构>.deb`：官方 Linux QQ 安装包，从 [im.qq.com/linuxqq](https://im.qq.com/linuxqq/index.shtml) 下载，架构与服务器一致 (`amd64` 或 `arm64`)；
   - `NapCat.Shell.zip`：NapCat 的构建产物，版本需支持所用的 QQ；
   - `install.sh`：安装 QQ 并注入 NapCat 的脚本。

### 2. 运行容器

只需要设置一个环境变量：

| 变量名 (Key) | 说明 / 示例值 (Value) |
| :--- | :--- |
| `TARGET_GROUP_ID` | 需要互通的 QQ 群号 (纯数字，例如 `123456789`)。 |

机器人小号不用填：第一次启动时扫码登录，之后重启会自动快速登录这个账号。

登录会话密钥和内部 Webhook 令牌都会自动生成，不需要填写。网站默认监听 `7860` 端口，平台通过 `PORT` 环境变量指定其他端口时会自动使用。

网站数据保存在容器的 `/data` 目录，机器人的登录状态和 NapCat 配置保存在 `/root/.config/QQ` 目录。要让重启和重新部署后数据不丢、也不用再扫码，需要：

1. 把 `/data` 和 `/root/.config/QQ` 挂成持久化存储 (volume/磁盘)。
2. 固定容器的主机名和 MAC 地址。QQ 会把登录状态和设备绑定，Docker 每次新建容器都会随机生成这两个值，不固定的话 QQ 会当成新设备，要求重新扫码。

以自己的服务器为例：

```bash
DOCKER_BUILDKIT=1 docker build -t wapchat-qq .
docker run -d --name wapchat-qq --restart=always --hostname wapchat-qq --mac-address 02:42:ac:11:00:42 -p 7860:7860 -e TARGET_GROUP_ID=123456789 -v wapchat-qq-data:/data -v wapchat-qq-login:/root/.config/QQ wapchat-qq
```

实测容器在 QQ 登录前约占 300MB 内存，登录后约 400MB，建议给容器至少 1GB 内存。会自动休眠的免费托管套餐不适合：休眠期间机器人离线。不能自定义主机名和 MAC 地址的托管平台，每次重新部署后都需要重新扫码。

### 3. 扫码登录机器人

1. 容器启动后查看日志 (`docker logs -f wapchat-qq` 或平台的日志页面)。
2. NapCatQQ 启动时会在日志里输出登录二维码 (或二维码链接)。
3. 用手机 QQ 登录机器人小号，扫描二维码完成登录。

## 使用

- **访问方式**：
  - XHTML 版：`你的域名/`，支持 XHTML 的手机浏览器和电脑浏览器都能用。
  - WML 版：`你的域名/wml/`，给只支持 WML 的更老机型用。
- **用户注册**：用户访问你的网站，输入账号、密码和申请理由后点击“注册”，账号进入待审核状态，暂时无法登录。
- **审批**：机器人会把申请（账号、地域、理由）发到 QQ 群里。**群主或群管理员**在群里发送下列指令即可，普通群成员发送无效：

| 指令 | 作用 |
| :--- | :--- |
| `帮助` | 列出所有指令。 |
| `待审核` | 列出当前所有待审核的账号和理由。 |
| `通过 账号名` | 通过审核，对方可以登录了。 |
| `拒绝 账号名` | 拒绝并删除待审核的账号。 |
| `封禁 账号名` | 封禁账号并立即踢下线。账号名和注册 IP 都不释放，对方没法换个名字重新注册。 |
| `解封 账号名` | 解除封禁。 |
| `删号 账号名` | 删除任意账号（包括已通过的），账号名和 IP 名额会释放。 |
| `重置密码 账号名` | 生成新密码，由机器人私聊发给发指令的管理员（需要先加机器人为好友）。 |
| `用户列表` / `用户列表 2` | 分页列出所有正式和已封禁的用户。 |
| `状态` | 显示用户数、在线人数、运行时长、聊天记录/图片/网盘数量和数据库文件大小。 |
| `删文件 文件名` | 从网盘中删除同名文件。 |

这些指令和机器人的回复只出现在 QQ 群里，不会转发到网页聊天室。

如果网页用户发了不合适的内容，管理员在 QQ 群里直接撤回机器人转发的那条消息即可，网页上会同步显示为已撤回。

### 存储容量

所有数据都在 `/data/wapchat.db` 一个文件里，备份或迁移时复制这个文件即可。本项目会自动清理旧数据：聊天记录保留最近 10 万条，图片保留最近 5000 张，网盘文件总量超过 2GB 时从最旧的开始删除，全部存满约占 2.3GB 磁盘。单个上传文件上限为 15MB。

## 协议

本项目采用 [MIT 许可证](./LICENSE) 开源。
