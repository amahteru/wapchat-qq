#!/bin/bash
if [ -z "$TARGET_GROUP_ID" ]; then
    echo "❌ 缺少环境变量 TARGET_GROUP_ID，请在部署平台的环境变量里填写。"
    exit 1
fi

QQ_DATA=/root/.config/QQ
mkdir -p "$QQ_DATA"
if [ -f "$QQ_DATA/machine-id" ]; then
    cp "$QQ_DATA/machine-id" /etc/machine-id
else
    cp /etc/machine-id "$QQ_DATA/machine-id"
fi
cp /etc/machine-id /var/lib/dbus/machine-id

export PORT=${PORT:-7860}
export WEBHOOK_TOKEN=$(python -c 'import secrets; print(secrets.token_hex(24))')
export NAPCAT_WORKDIR=$QQ_DATA/NapCat

NAPCAT_CONFIG=$NAPCAT_WORKDIR/config
mkdir -p "$NAPCAT_CONFIG"
BOT_QQ=$(ls -t "$NAPCAT_CONFIG"/onebot11_*.json 2>/dev/null | head -n 1 | grep -oE '[0-9]+\.json$' | cut -d. -f1)

for file in "$NAPCAT_CONFIG/onebot11.json" ${BOT_QQ:+"$NAPCAT_CONFIG/onebot11_$BOT_QQ.json"}; do
    cat <<JSON > "$file"
{"network":{"httpServers":[{"name":"flask","enable":true,"port":3000,"host":"127.0.0.1","enableCors":false,"enableWebsocket":false,"messagePostFormat":"array"}],"httpClients":[{"name":"webhook","enable":true,"url":"http://127.0.0.1:${PORT}/webhook?token=${WEBHOOK_TOKEN}","messagePostFormat":"array"}],"websocketServers":[],"websocketClients":[]}}
JSON
done

trap 'kill 0' TERM INT

if [ -n "$BOT_QQ" ]; then
    echo "🚀 启动 QQ 机器人 (快速登录 $BOT_QQ) 和网站 (端口 $PORT)..."
else
    echo "🚀 启动 QQ 机器人和网站 (端口 $PORT)，首次运行请在日志里扫码登录机器人..."
fi
xvfb-run -a /root/Napcat/opt/QQ/qq --no-sandbox ${BOT_QQ:+-q "$BOT_QQ"} &
gunicorn app:app --bind 0.0.0.0:$PORT --workers 1 --threads 16 --timeout 120 &

wait -n
echo "❌ QQ 机器人或网站已退出，容器随之退出。"
kill 0
