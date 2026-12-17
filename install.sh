#!/usr/bin/env bash
# usb-passthrough-web 安装脚本（用户级，不需要 root）
#
#   ./install.sh            安装并启动
#   ./install.sh --uninstall
set -euo pipefail

APP="usb-passthrough-web"
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/${APP}.py"
BIN="$HOME/.local/bin/${APP}"
UNIT_DIR="$HOME/.config/systemd/user"
UNIT="${UNIT_DIR}/${APP}.service"

if [[ "${1:-}" == "--uninstall" ]]; then
  systemctl --user disable --now "${APP}.service" 2>/dev/null || true
  rm -f "$BIN" "$UNIT"
  systemctl --user daemon-reload
  echo "已卸载（配置保留在 ~/.config/usb-passthrough-web/）"
  exit 0
fi

command -v python3 >/dev/null || { echo "需要 python3"; exit 1; }
command -v virsh   >/dev/null || { echo "需要 libvirt（virsh）"; exit 1; }
id -nG | grep -qw libvirt || echo "警告：当前用户不在 libvirt 组，virsh 可能没权限"

install -Dm755 "$SRC" "$BIN"
mkdir -p "$UNIT_DIR"
cat > "$UNIT" <<EOF
[Unit]
Description=USB passthrough web manager for KVM
After=graphical-session.target

[Service]
Type=simple
ExecStart=/usr/bin/python3 ${BIN}
Restart=on-failure
RestartSec=3

[Install]
WantedBy=default.target
EOF

# 迁移：停掉旧版（若存在）
systemctl --user disable --now usb-web.service 2>/dev/null || true

systemctl --user daemon-reload
systemctl --user enable "${APP}.service"
systemctl --user restart "${APP}.service" 2>/dev/null || systemctl --user start "${APP}.service"
sleep 1

# 初始密码（仅首次生成）
INIT_PW="$("$BIN" --init 2>/dev/null || true)"
[[ -n "$INIT_PW" ]] && echo "$INIT_PW"
systemctl --user is-active "${APP}.service" >/dev/null \
  && echo "已安装并启动：$BIN" \
  || { echo "启动失败，查看：systemctl --user status ${APP}"; exit 1; }

echo
echo "打开： http://$(hostname -I 2>/dev/null | awk '{print $1}'):8765/"
echo "配置： ~/.config/usb-passthrough-web/config.json"
echo "改密码：${BIN} --set-password"
echo "换端口：编辑配置里的 port，然后 systemctl --user restart ${APP}"
