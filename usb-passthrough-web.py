#!/usr/bin/env python3
"""
usb-passthrough-web — 用浏览器管理 KVM 虚拟机的 USB 直通

用途：在虚拟机里（或同一局域网的任何设备上）打开网页，就能看到主机上的
所有 USB 装置，并把它们挂进/拔出任意一台正在运行的虚拟机。

功能
  * 多虚拟机：下拉选择目标虚拟机，状态实时显示
  * 直通 / 拔出：一次性热插拔（attach-device --live）
  * 自动：插上就自动直通（每 2 秒扫描，规则按虚拟机分别保存）
  * 固定：写进该虚拟机的持久配置，开机自动挂上（装置缺失会导致开不了机）

用法
  usb-passthrough-web                 # 默认 0.0.0.0:8765
  USB_WEB_PORT=9000 usb-passthrough-web
  浏览器打开 http://<主机IP>:8765/

配置：~/.config/usb-passthrough-web/config.json
  { "port": 8765, "bind": "0.0.0.0", "vm": "win11", "auto": {"win11": ["174c:0c1d"]} }

依赖：python3（仅标准库）、libvirt（virsh）、当前用户在 libvirt 组里。
"""
import contextlib
import fcntl
import getpass
import hashlib
import hmac
import http.server
import json
import os
import re
import secrets
import shlex
import socketserver
import subprocess
import sys
import tempfile
import threading
import urllib.parse

APP      = "usb-passthrough-web"
PLUGIN_AUTO_SERVICE = "usb-passthrough-cockpit-auto.service"
CFG_DIR  = os.path.expanduser(os.environ.get("USB_WEB_CFG", "~/.config/usb-passthrough-web"))
CFG_F    = os.path.join(CFG_DIR, "config.json")
LOCK     = threading.Lock()
DEFAULTS = {"port": 8765, "bind": "0.0.0.0", "vm": "", "auto": {},
            "secret": "", "password": ""}


# ------------------------------------------------------------------ 配置
def load_cfg() -> dict:
    cfg = dict(DEFAULTS)
    try:
        with open(CFG_F, encoding="utf-8") as f:
            cfg.update(json.load(f))
    except Exception:
        pass
    cfg["port"] = int(os.environ.get("USB_WEB_PORT", cfg["port"]))
    cfg["bind"] = os.environ.get("USB_WEB_BIND", cfg["bind"])
    return cfg


@contextlib.contextmanager
def cfg_lock():
    """跨进程排他锁：与 Cockpit 插件共用同一个 <config>.lock 文件。"""
    os.makedirs(CFG_DIR, exist_ok=True)
    fd = os.open(CFG_F + ".lock", os.O_CREAT | os.O_RDWR, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        with contextlib.suppress(OSError):
            fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def save_cfg(cfg: dict):
    """原子写入配置，避免与 Cockpit 插件同时读写时产生半截文件。"""
    os.makedirs(CFG_DIR, exist_ok=True)
    try:
        mode = os.stat(CFG_F).st_mode & 0o777
    except OSError:
        mode = 0o644
    fd, tmp = tempfile.mkstemp(prefix=".config-", suffix=".json", dir=CFG_DIR)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2, ensure_ascii=False)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, CFG_F)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


# ------------------------------------------------------------------ 鉴权
COOKIE = "usbweb"


def hash_pw(pw: str, hmac_iter: int = 120_000) -> str:
    salt = secrets.token_hex(16)
    h = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), hmac_iter)
    return f"pbkdf2${hmac_iter}${salt}${h.hex()}"


def verify_pw(pw: str, stored: str) -> bool:
    try:
        algo, iters, salt, digest = stored.split("$")
        if algo != "pbkdf2":
            return False
        h = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), int(iters))
        return hmac.compare_digest(h.hex(), digest)
    except Exception:
        return False


def ensure_secret(cfg: dict) -> dict:
    if not cfg.get("secret"):
        cfg["secret"] = secrets.token_hex(32)
        save_cfg(cfg)
    return cfg


def session_token(cfg: dict) -> str:
    return hmac.new(bytes.fromhex(cfg["secret"]), b"usbweb-v1", hashlib.sha256).hexdigest()


def set_password(pw: str):
    with cfg_lock():
        cfg = ensure_secret(load_cfg())
        cfg["password"] = hash_pw(pw)
        save_cfg(cfg)


def init_random_password() -> str:
    with cfg_lock():
        cfg = ensure_secret(load_cfg())
        if cfg.get("password"):
            return ""
        pw = secrets.token_urlsafe(9)
        cfg["password"] = hash_pw(pw)
        save_cfg(cfg)
        return pw


# ------------------------------------------------------------------ libvirt
def virsh(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["virsh", "-c", "qemu:///system", *args],
        capture_output=True, text=True, timeout=25,
    )


def list_vms() -> list:
    """回传 [{name, state, running}]，按名称排序。"""
    names = [n for n in virsh("list", "--all", "--name").stdout.split() if n]
    running = set(virsh("list", "--state-running", "--name").stdout.split())
    return [{"name": n, "running": n in running} for n in sorted(names)]


def vm_running(vm: str) -> bool:
    return vm in virsh("list", "--state-running", "--name").stdout.split()


def attached_ids(vm: str) -> set:
    xml = virsh("dumpxml", vm).stdout
    return {
        f"{v}:{p}"
        for v, p in re.findall(
            r"<vendor id='0x([0-9a-f]+)'/>\s*<product id='0x([0-9a-f]+)'/>", xml
        )
    }


def fixed_ids(vm: str) -> set:
    xml = virsh("dumpxml", "--inactive", vm).stdout
    return {
        f"{v}:{p}"
        for v, p in re.findall(
            r"<vendor id='0x([0-9a-f]+)'/>\s*<product id='0x([0-9a-f]+)'/>", xml
        )
    }


def list_devices() -> list:
    out = subprocess.run(["lsusb"], capture_output=True, text=True).stdout
    devs = []
    for line in out.splitlines():
        m = re.match(r"Bus (\d+) Device (\d+): ID ([0-9a-f]{4}):([0-9a-f]{4})\s*(.*)", line)
        if not m:
            continue
        bus, dev, vid, pid, name = m.groups()
        if vid == "1d6b":                     # root hub
            continue
        devs.append({
            "id": f"{vid}:{pid}", "vid": vid, "pid": pid,
            "name": name.strip() or "(無名稱)", "bus": f"{bus}-{dev}",
        })
    return devs


def _hostdev_xml(dev: str) -> str:
    vid, pid = dev.split(":")
    return (
        "<hostdev mode='subsystem' type='usb' managed='yes'>\n"
        f"  <source><vendor id='0x{vid}'/><product id='0x{pid}'/></source>\n"
        "</hostdev>"
    )


def hotplug(vm: str, dev: str, add: bool) -> tuple:
    path = f"/tmp/{APP}-{vm}-{dev.replace(':', '-')}.xml"
    with open(path, "w", encoding="utf-8") as f:
        f.write(_hostdev_xml(dev))
    r = virsh("attach-device" if add else "detach-device", vm, path, "--live")
    return r.returncode == 0, (r.stdout + r.stderr).strip() or "ok"


# ------------------------------------------------------------------ 固定直通
def set_fixed(vm: str, dev: str, on: bool) -> tuple:
    """增删虚拟机持久配置里的 hostdev。libvirt 会重排缩排，
       所以按「区块 + 内容」匹配，不依赖固定格式。"""
    vid, pid = dev.split(":")
    xml = virsh("dumpxml", "--inactive", vm).stdout
    if "  </devices>" not in xml:
        return False, "无法解析虚拟机 XML（虚拟机不存在？）"

    pat = re.compile(r"[ \t]*<hostdev[^>]*type='usb'[^>]*>.*?</hostdev>\n", re.S)
    found = [
        m for m in pat.finditer(xml)
        if f"vendor id='0x{vid}'" in m.group(0) and f"product id='0x{pid}'" in m.group(0)
    ]
    if on:
        if found:
            return True, "已经在固定清单里"
        xml = xml.replace("  </devices>", "    " + _hostdev_xml(dev) + "\n  </devices>", 1)
    else:
        if not found:
            return True, "本来就不在固定清单里"
        m = found[0]
        xml = xml[:m.start()] + xml[m.end():]

    path = f"/tmp/{APP}-inactive.xml"
    with open(path, "w", encoding="utf-8") as f:
        f.write(xml)
    r = virsh("define", path)
    return r.returncode == 0, (r.stdout + r.stderr).strip() or "ok"


# ------------------------------------------------------------------ 自动直通
def plugin_auto_daemon_handles(target_cfg: str) -> bool:
    """Cockpit 插件的后台服务是否正在运行，并且读取的是同一份配置文件。

    若是，则由插件守护进程负责自动直通，本进程不再重复扫描/挂载。
    """
    target = os.path.realpath(target_cfg)
    for scope in ("system", "user"):
        cmd = ["systemctl"]
        if scope == "user":
            cmd.append("--user")
        cmd += ["show", "-p", "ActiveState", "-p", "Environment", PLUGIN_AUTO_SERVICE]
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=4)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if p.returncode != 0:
            continue
        props = {}
        for line in p.stdout.splitlines():
            key, sep, value = line.partition("=")
            if sep:
                props[key.strip()] = value.strip()
        if props.get("ActiveState") != "active":
            continue
        try:
            tokens = shlex.split(props.get("Environment", ""))
        except ValueError:
            tokens = props.get("Environment", "").split()
        for token in tokens:
            if token.startswith("USB_PASSTHROUGH_CONFIG="):
                candidate = token.split("=", 1)[1]
                if candidate and os.path.realpath(candidate) == target:
                    return True
    return False


def auto_tick():
    cfg = load_cfg()
    rules = cfg.get("auto") or {}
    if not rules or plugin_auto_daemon_handles(CFG_F):
        return
    running = set(virsh("list", "--state-running", "--name").stdout.split())
    for vm, ids in list(rules.items()):
        if not ids or vm not in running:
            continue
        have = attached_ids(vm)
        for d in list_devices():
            if d["id"] in ids and d["id"] not in have:
                ok, out = hotplug(vm, d["id"], True)
                if ok:
                    print(f"[auto] {vm} <- {d['id']}", flush=True)


def auto_loop():
    while True:
        try:
            auto_tick()
        except Exception as e:
            print("[auto] error:", e, flush=True)
        threading.Event().wait(2)


# ------------------------------------------------------------------ 页面
PAGE = r"""<!doctype html>
<html lang="zh">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>USB 直通</title>
<style>
  :root { color-scheme: dark; }
  body { font: 15px/1.5 system-ui, sans-serif; margin: 0; padding: 22px;
         background: #16181d; color: #e6e6e6; }
  h1 { font-size: 18px; margin: 0 0 4px; }
  .sub { color: #8b93a1; font-size: 13px; margin-bottom: 14px; }
  select { font: inherit; background: #22262f; color: #e6e6e6; border: 1px solid #333a46;
           border-radius: 7px; padding: 4px 8px; }
  table { width: 100%; border-collapse: collapse; margin-top: 12px; }
  th, td { text-align: left; padding: 8px 10px; border-bottom: 1px solid #262a33;
           vertical-align: middle; }
  th { color: #8b93a1; font-weight: 500; font-size: 13px; }
  tr.attached td { background: #17251a; }
  .tag { display: inline-block; padding: 1px 8px; border-radius: 10px; font-size: 12px; }
  .on  { background: #1f4d2b; color: #8fe0a2; }
  .off { background: #2a2f3a; color: #9aa3b2; }
  button { font: inherit; padding: 5px 13px; border-radius: 7px; border: 0;
           cursor: pointer; background: #2f6feb; color: #fff; }
  button.danger { background: #b33; }
  button:disabled { opacity: .45; cursor: default; }
  label.chk { display: inline-flex; gap: 5px; align-items: center;
              color: #b9c0cc; font-size: 13px; cursor: pointer; }
  .msg { margin: 14px 0 0; font-size: 13px; color: #d9a; min-height: 20px; }
  .hint { color: #6f7787; font-size: 12px; margin-top: 14px; }
</style>
</head>
<body>
<h1>USB 直通 <a href="/logout" style="float:right;font-size:13px;color:#8b93a1;font-weight:400">退出</a></h1>
<div class="sub">目标虚拟机
  <select id="vm"></select>
  <span id="state" style="color:#8b93a1"></span>
</div>
<table>
  <thead><tr>
    <th>装置</th><th>ID</th><th>状态</th>
    <th style="width:64px">自动</th><th style="width:64px">固定</th>
    <th style="width:96px"></th>
  </tr></thead>
  <tbody id="rows"></tbody>
</table>
<div class="msg" id="msg"></div>
<div class="hint">自动＝插上就直通　固定＝写进虚拟机配置、开机就挂（装置不在会导致开不了机）</div>
<script>
const rows  = document.getElementById('rows');
const msgEl = document.getElementById('msg');
const sel   = document.getElementById('vm');
const stEl  = document.getElementById('state');
let current = null;
const say = t => msgEl.textContent = t;

async function api(p) {
  const r = await fetch(p);
  if (!r.ok) throw new Error((await r.text()).trim());
  return r.json();
}

function chk(on, handler) {
  const l = document.createElement('label');
  l.className = 'chk';
  const i = document.createElement('input');
  i.type = 'checkbox'; i.checked = on;
  i.onchange = () => handler(i.checked);
  l.appendChild(i);
  return l;
}

async function loadVms() {
  const d = await api('/api/vms');
  sel.innerHTML = '';
  for (const v of d.vms) {
    const o = document.createElement('option');
    o.value = v.name;
    o.textContent = v.name + (v.running ? '' : '（未运行）');
    if (v.name === d.selected) o.selected = true;
    sel.appendChild(o);
  }
  current = d.selected;
}

async function loadDevices() {
  if (!current) return;
  try {
    const d = await api('/api/devices?vm=' + encodeURIComponent(current));
    stEl.textContent = d.running ? '(运行中)' : '(未运行)';
    rows.innerHTML = '';
    for (const dev of d.devices) {
      const tr = document.createElement('tr');
      if (dev.attached) tr.className = 'attached';
      tr.innerHTML = `<td>${dev.name}</td><td><code>${dev.id}</code></td>
        <td><span class="tag ${dev.attached ? 'on' : 'off'}">${dev.attached ? '已直通' : '在主機'}</span></td>`;
      const tdA = document.createElement('td');
      tdA.appendChild(chk(dev.auto, async on => {
        await api(`/api/auto?vm=${encodeURIComponent(current)}&id=${dev.id}&on=${on ? 1 : 0}`);
        say(`${dev.id} 自动：${on ? '开' : '关'}`); loadDevices();
      }));
      const tdF = document.createElement('td');
      tdF.appendChild(chk(dev.fixed, async on => {
        try {
          const r = await api(`/api/fixed?vm=${encodeURIComponent(current)}&id=${dev.id}&on=${on ? 1 : 0}`);
          say(r.ok ? `${dev.id} 固定：${on ? '开' : '关'}` : '失败：' + r.msg);
        } catch (e) { say('失败：' + e.message); }
        loadDevices();
      }));
      const tdO = document.createElement('td');
      const btn = document.createElement('button');
      btn.textContent = dev.attached ? '拔出' : '直通';
      if (dev.attached) btn.className = 'danger';
      btn.disabled = !d.running;
      btn.onclick = async () => {
        btn.disabled = true;
        try {
          const r = await api(`/api/${dev.attached ? 'detach' : 'attach'}?vm=${encodeURIComponent(current)}&id=${dev.id}`);
          say(r.ok ? `${dev.id}：${r.msg}` : '失败：' + r.msg);
        } catch (e) { say('失败：' + e.message); }
        loadDevices();
      };
      tdO.appendChild(btn);
      tr.appendChild(tdA); tr.appendChild(tdF); tr.appendChild(tdO);
      rows.appendChild(tr);
    }
  } catch (e) { say('读取失败：' + e.message); }
}

sel.onchange = async () => {
  current = sel.value;
  await api('/api/select?vm=' + encodeURIComponent(current));
  loadDevices();
};

(async () => { await loadVms(); await loadDevices(); })();
setInterval(loadDevices, 4000);
</script>
</body>
</html>
"""


LOGIN = r"""<!doctype html>
<html lang="zh"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>登录 · USB 直通</title>
<style>
 :root{color-scheme:dark}
 body{font:15px/1.5 system-ui,sans-serif;background:#16181d;color:#e6e6e6;
      display:flex;min-height:100vh;align-items:center;justify-content:center;margin:0}
 form{background:#1d2129;padding:28px 30px;border-radius:14px;width:300px;
      box-shadow:0 8px 40px #0006}
 h1{font-size:17px;margin:0 0 16px}
 input{width:100%;box-sizing:border-box;font:inherit;padding:9px 11px;border-radius:8px;
       border:1px solid #333a46;background:#22262f;color:#e6e6e6;margin-bottom:12px}
 button{width:100%;font:inherit;padding:9px;border-radius:8px;border:0;cursor:pointer;
        background:#2f6feb;color:#fff}
 .err{color:#e08; font-size:13px; min-height:18px; margin:-4px 0 8px}
</style></head>
<body>
<form method="post" action="/login">
  <h1>USB 直通</h1>
  <input type="password" name="password" placeholder="密码" autofocus required>
  <div class="err">__ERR__</div>
  <button type="submit">登录</button>
</form>
</body></html>
"""

class Handler(http.server.BaseHTTPRequestHandler):
    server_version = APP + "/3.0"

    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="text/html; charset=utf-8"):
        if isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False), "application/json; charset=utf-8")

    def _authed(self, cfg: dict) -> bool:
        raw = self.headers.get("Cookie", "")
        want = session_token(cfg)
        for part in raw.split(";"):
            k, _, v = part.strip().partition("=")
            if k == COOKIE and v and hmac.compare_digest(v, want):
                return True
        return False

    def do_POST(self):
        if self.path != "/login":
            return self._send(404, "not found", "text/plain; charset=utf-8")
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n).decode("utf-8", "replace")
        pw = urllib.parse.parse_qs(body).get("password", [""])[0]
        with cfg_lock():
            cfg = ensure_secret(load_cfg())
        if not cfg.get("password") or not verify_pw(pw, cfg["password"]):
            return self._send(200, LOGIN.replace("__ERR__", "密码错误"))
        self.send_response(302)
        self.send_header("Location", "/")
        self.send_header("Set-Cookie",
            f"{COOKIE}={session_token(cfg)}; Path=/; Max-Age=2592000; HttpOnly; SameSite=Lax")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(u.query)
        path, vm, dev = u.path, qs.get("vm", [""])[0], qs.get("id", [""])[0]

        if path == "/logout":
            self.send_response(302)
            self.send_header("Location", "/")
            self.send_header("Set-Cookie", f"{COOKIE}=; Path=/; Max-Age=0; HttpOnly")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        with cfg_lock():
            cfg0 = ensure_secret(load_cfg())
        if not self._authed(cfg0):
            if path.startswith("/api/"):
                msg = "未登录" if cfg0.get("password") else "尚未设置密码，请运行 usb-passthrough-web --init"
                return self._json({"ok": False, "msg": msg}, 401)
            hint = "" if cfg0.get("password") else "尚未设置密码：请在终端运行 usb-passthrough-web --init"
            return self._send(200, LOGIN.replace("__ERR__", hint))
        if path == "/login":
            return self._send(200, LOGIN.replace("__ERR__", ""))
        valid = bool(re.fullmatch(r"[0-9a-f]{4}:[0-9a-f]{4}", dev))
        on = qs.get("on", ["1"])[0] in ("1", "yes", "true")

        if path in ("/", "/index.html"):
            return self._send(200, PAGE)

        if path == "/api/vms":
            vms = list_vms()
            with cfg_lock():
                cfg = load_cfg()
                if not cfg.get("vm") or cfg["vm"] not in [v["name"] for v in vms]:
                    run = [v["name"] for v in vms if v["running"]]
                    cfg["vm"] = run[0] if run else (vms[0]["name"] if vms else "")
                    save_cfg(cfg)
            return self._json({"ok": True, "vms": vms, "selected": cfg["vm"]})

        if path == "/api/select":
            if vm and vm in [v["name"] for v in list_vms()]:
                with cfg_lock():
                    cfg = load_cfg()
                    cfg["vm"] = vm
                    save_cfg(cfg)
                return self._json({"ok": True, "vm": vm})
            return self._json({"ok": False, "msg": "虚拟机不存在"}, 400)

        cfg = load_cfg()
        vm = vm or cfg.get("vm") or ""

        if path == "/api/devices":
            if not vm:
                return self._json({"ok": False, "msg": "没有可用的虚拟机"}, 404)
            att, fx = attached_ids(vm), fixed_ids(vm)
            auto = set((cfg.get("auto") or {}).get(vm, []))
            devs = list_devices()
            for d in devs:
                d["attached"] = d["id"] in att
                d["fixed"]    = d["id"] in fx
                d["auto"]     = d["id"] in auto
            return self._json({"ok": True, "vm": vm, "running": vm_running(vm), "devices": devs})

        if path in ("/api/attach", "/api/detach"):
            if not valid:
                return self._json({"ok": False, "msg": "id 格式错误"}, 400)
            if not vm_running(vm):
                return self._json({"ok": False, "msg": "虚拟机未运行"}, 409)
            ok, out = hotplug(vm, dev, path.endswith("attach"))
            return self._json({"ok": ok, "msg": out.splitlines()[-1] if out else "ok"})

        if path == "/api/auto":
            if not valid:
                return self._json({"ok": False, "msg": "id 格式错误"}, 400)
            with LOCK, cfg_lock():
                cfg = load_cfg()
                auto = cfg.setdefault("auto", {}).setdefault(vm, [])
                if on and dev not in auto:
                    auto.append(dev)
                if not on and dev in auto:
                    auto.remove(dev)
                save_cfg(cfg)
            return self._json({"ok": True, "msg": "auto " + ("on" if on else "off")})

        if path == "/api/fixed":
            if not valid:
                return self._json({"ok": False, "msg": "id 格式错误"}, 400)
            with LOCK:
                ok, out = set_fixed(vm, dev, on)
            return self._json({"ok": ok, "msg": out.splitlines()[-1] if out else "ok"})

        return self._json({"ok": False, "msg": "not found"}, 404)


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


def main():
    if "--set-password" in sys.argv:
        pw = os.environ.get("USB_WEB_PASSWORD") or getpass.getpass("新密码: ")
        if not os.environ.get("USB_WEB_PASSWORD"):
            if getpass.getpass("再输入一次: ") != pw:
                sys.exit("两次输入不一致")
        if len(pw) < 4:
            sys.exit("密码至少 4 位")
        set_password(pw)
        print("密码已更新")
        return
    if "--init" in sys.argv:
        pw = init_random_password()
        if pw:
            print(f"初始密码: {pw}")
        else:
            print("已存在密码，未改动")
        return

    cfg = load_cfg()
    if not cfg.get("password"):
        print("警告：尚未设置密码，请在终端运行 usb-passthrough-web --init", flush=True)
    threading.Thread(target=auto_loop, daemon=True).start()
    try:
        srv = Server((cfg["bind"], cfg["port"]), Handler)
    except OSError as e:
        sys.exit(f"无法监听 {cfg['bind']}:{cfg['port']} — {e}")
    print(f"{APP} 已启动： http://{cfg['bind']}:{cfg['port']}/", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
