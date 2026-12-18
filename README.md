# USB Passthrough Web

用浏览器管理 KVM/QEMU 虚拟机的 USB 直通。装在一台跑 libvirt 的主机上，
之后在虚拟机里（或局域网任何设备上）打开网页，就能把主机上的 USB 装置
挂进/拔出任意一台虚拟机。

```
┌──────────────────────────── 主机（libvirt）────────────────────────────┐
│  usb-passthrough-web  ←─ 浏览器（虚拟机内 / 手机 / 另一台电脑）        │
│        │ virsh attach-device --live                                   │
│        ▼                                                              │
│   ┌─ win11 ────┐   ┌─ ubuntu ──┐   ┌─ macos ───┐                      │
│   └────────────┘   └───────────┘   └───────────┘                      │
└────────────────────────────────────────────────────────────────────────┘
```

## 安装

### 方式一：pacman 套件（推荐）

```bash
makepkg -f                          # 生成 usb-passthrough-web-<ver>-any.pkg.tar.zst
sudo pacman -U usb-passthrough-web-*.pkg.tar.zst
usb-passthrough-web --init          # 生成登录密码（打印一次）
systemctl --user enable --now usb-passthrough-web
```

套件内容：

| 路径 | 说明 |
| --- | --- |
| `/usr/bin/usb-passthrough-web` | 主程序 |
| `/usr/lib/systemd/user/usb-passthrough-web.service` | 用户级 systemd 单元 |
| `/usr/share/doc/usb-passthrough-web/README.md` | 文档 |
| `/usr/share/licenses/usb-passthrough-web/LICENSE` | MIT |

### 方式二：脚本安装（不需要打包，装到用户目录）

```bash
./install.sh          # 装到 ~/.local/bin，注册 systemd 用户服务并启动
./install.sh --uninstall
```

要求：`python3`（只用标准库）、`virsh`、当前用户在 `libvirt` 组里。

## 使用

浏览器打开 `http://<主机IP>:8765/`，输入密码登录（首次安装时终端会打印初始密码），
右上角下拉框选目标虚拟机，然后：

| 操作 | 说明 |
| --- | --- |
| **直通 / 拔出** | 一次性热插拔，立即生效（`attach-device --live`） |
| **自动** | 该装置一插上就自动直通（后台每 2 秒扫描，规则按虚拟机保存） |
| **固定** | 写进虚拟机的持久配置，虚拟机开机就挂上 |

「固定」慎用：装置不在主机上时，虚拟机会**启动失败**（libvirt 找不到设备）。
插拔频繁的东西（手机、U 盘）用「自动」；长期插着的（键盘、网卡、声卡）才用「固定」。

## 密码

- 首次安装时自动生成，打印在安装输出里（只显示一次）
- 修改：`usb-passthrough-web --set-password`（交互输入两次）
- 密码以 PBKDF2-SHA256 加盐哈希存在配置里，登录后用 HttpOnly cookie 保持 30 天
- 页面右上角「退出」可清除登录状态
- 忘记密码：删掉配置里的 `password` 字段，再跑 `usb-passthrough-web --init` 生成新的

## 配置

`~/.config/usb-passthrough-web/config.json`

```json
{
  "port": 8765,
  "bind": "0.0.0.0",
  "vm": "win11",
  "auto": {
    "win11": ["174c:0c1d"],
    "ubuntu": ["046d:c52b"]
  }
}
```

- `port` / `bind`：监听地址；也可用环境变量 `USB_WEB_PORT`、`USB_WEB_BIND` 覆盖
- `vm`：上次选中的虚拟机
- `auto`：每台虚拟机的自动直通清单（VID:PID）

改完 `systemctl --user restart usb-passthrough-web`。

## 与 Cockpit 插件共享自动直通

如果同时安装了 `cockpit-usb-passthrough`（其后台服务 `usb-passthrough-cockpit-auto.service`
通过 `USB_PASSTHROUGH_CONFIG` 使用同一份 `~/.config/usb-passthrough-web/config.json`）：

- 两个界面共享同一份 `auto` 规则，插件只更新 `auto`，本文件的其它字段保持不变。
- 配置文件读写使用 `<config>.lock` 跨进程文件锁和原子替换，避免并发覆盖。
- 当插件后台服务正在运行且使用同一配置时，本程序的自动直通循环会让出扫描，由插件服务负责挂载，
  避免两个守护进程重复操作；插件服务未运行或使用不同配置时，仍由本程序扫描。

## 安全

网页本身有密码登录（cookie 会话），但仍建议监听地址用防火墙限制来源——
密码保护的是「谁在用这个界面」，防火墙保护的是「谁能连到这个端口」：

```bash
sudo ufw allow from 192.168.1.0/24 to any port 8765 proto tcp
```

只想本机访问就把配置里的 `bind` 改成 `127.0.0.1`。

## 已知限制

- 同一个 VID:PID 有多个装置时只能按 VID:PID 操作（无法区分具体是哪一颗）
- 装置在快充/刷机等模式下 VID:PID 会变，需要重新勾选
- 直通后主机就看不到该装置；拔出后几秒内会回到主机
