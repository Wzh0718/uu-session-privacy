#!/usr/bin/python3
"""GNOME 物理屏幕防窥开关。用系统 Python 启动图形界面。"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

from gi.repository import Gio, GLib


DISPLAY = "org.gnome.Mutter.DisplayConfig"
UNIT = "local-display-privacy.service"
AUTO_UNIT = "uu-session-privacy.service"
SCRIPT = Path(__file__).resolve()
STATE = Path(GLib.get_user_runtime_dir()) / "local-display-privacy" / "gamma.json"
ERROR = STATE.with_name("error.txt")
AUTO_STATE = STATE.with_name("auto-gamma.json")
SESSION = STATE.with_name("uu-connected")


def display_call(method, args=None):
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    return bus.call_sync(
        DISPLAY, "/org/gnome/Mutter/DisplayConfig", DISPLAY, method,
        args, None, Gio.DBusCallFlags.NONE, 3000, None,
    ).unpack()


def monitors():
    serial, _, outputs, *_ = display_call("GetResources")
    current, _, layouts, _ = display_call("GetCurrentState")
    if current != serial:
        raise RuntimeError("显示器配置正在变化，请稍后重试")
    active = {out[4]: out[2] for out in outputs if out[2] >= 0}
    return serial, [
        (list(spec), active[spec[0]], primary)
        for _, _, _, _, primary, specs, _ in layouts
        for spec in specs if spec[0] in active
    ]


def read_gamma(serial, crtc):
    return list(display_call("GetCrtcGamma", GLib.Variant("(uu)", (serial, crtc))))


def write_gamma(serial, crtc, rgb):
    display_call("SetCrtcGamma", GLib.Variant("(uuaqaqaq)", (serial, crtc, *rgb)))


def save_snapshot(path, saved):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(saved))
    tmp.replace(path)


def blackout(target, path=STATE, refresh=False):
    if path.exists() and not refresh:
        raise RuntimeError("上次的显示器设置仍待恢复，请先点“立即恢复”")
    serial, screens = monitors()
    if target == "secondary":
        primary_crtcs = {crtc for _, crtc, primary in screens if primary}
        screens = [s for s in screens if not s[2] and s[1] not in primary_crtcs][:1]
    if not screens:
        raise RuntimeError("未找到目标显示器")

    saved = json.loads(path.read_text()) if path.exists() else []
    saved_count = len(saved)
    original = {tuple(item["monitor"]): item["gamma"] for item in saved}
    to_blacken = []
    for spec, crtc, _ in screens:
        rgb = read_gamma(serial, crtc)
        if not all(rgb):
            raise RuntimeError(f"{spec[0]} 没有可保存的有效色表")
        if tuple(spec) not in original:
            saved.append({"monitor": spec, "gamma": rgb})
            original[tuple(spec)] = rgb
        if any(any(channel) for channel in rgb):
            to_blacken.append((spec, crtc, rgb))

    if len(saved) != saved_count:
        save_snapshot(path, saved)
    for spec, crtc, rgb in to_blacken:
        black = [[0] * len(ch) for ch in rgb]
        write_gamma(serial, crtc, black)
        if read_gamma(serial, crtc) != black:
            raise RuntimeError(f"{spec[0]} 没有接受黑色色表")
        print(f"{spec[0]} 已读回全黑色表", flush=True)


def restore(path=STATE, defer_unplugged=False):
    if not path.exists():
        return
    serial, screens = monitors()
    saved = json.loads(path.read_text())
    by_monitor = {tuple(spec): crtc for spec, crtc, _ in screens}
    errors = []
    pending = []
    for item in saved:
        spec, rgb = item["monitor"], item["gamma"]
        if defer_unplugged and tuple(spec) not in by_monitor:
            pending.append(item)
            continue
        try:
            crtc = by_monitor[tuple(spec)]
            current = read_gamma(serial, crtc)
            if current == rgb:
                continue
            if list(map(len, current)) != list(map(len, rgb)):
                raise RuntimeError("色表长度已改变")
            write_gamma(serial, crtc, rgb)
            if read_gamma(serial, crtc) != rgb:
                raise RuntimeError("读回的色表与原值不符")
            print(f"{spec[0]} 已核对恢复后的色表", flush=True)
        except (GLib.Error, KeyError, RuntimeError) as err:
            pending.append(item)
            errors.append(f"{spec[0]} 恢复失败：{err}")
    if not pending:
        path.unlink()
    elif len(pending) != len(saved):
        save_snapshot(path, pending)
    if errors:
        raise RuntimeError("\n".join(errors))


def run_command(args):
    result = subprocess.run(args, capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "命令执行失败")


def auto_running():
    return subprocess.run(
        ["systemctl", "--user", "is-active", "--quiet", AUTO_UNIT],
    ).returncode == 0


def uu_connected():
    result = subprocess.run(["pw-dump", "-N"], check=True, capture_output=True, timeout=4)
    graph = json.loads(result.stdout)
    if not any(item["type"] == "PipeWire:Interface:Core" for item in graph):
        raise ValueError("PipeWire 状态暂不可用")
    clients = {
        item["id"] for item in graph if item["type"] == "PipeWire:Interface:Client"
        and item["info"]["props"].get("application.process.binary") == "uuyc_server"
    }
    return any(
        item["info"]["props"].get("client.id") in clients
        and item["info"]["props"].get("media.class") == "Stream/Input/Video"
        for item in graph if item["type"] == "PipeWire:Interface:Node"
    )


def lock_desktop():
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    bus.call_sync(
        "org.gnome.ScreenSaver", "/org/gnome/ScreenSaver", "org.gnome.ScreenSaver",
        "Lock", None, None, Gio.DBusCallFlags.NONE, 4000, None,
    )
    for _ in range(8):
        hint = subprocess.run(
            ["loginctl", "show-session", "auto", "-p", "LockedHint", "--value"],
            capture_output=True, text=True, check=True, timeout=2,
        )
        if hint.stdout.strip() == "yes":
            print("已确认桌面锁定", flush=True)
            return
        time.sleep(.5)
    raise RuntimeError("桌面尚未确认锁定")


def watch_sessions():
    SESSION.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    seen = SESSION.exists()
    missing_since = None
    locked = False
    refresh_at = 0
    last_error = None
    while True:
        try:
            connected = uu_connected()
        except (OSError, subprocess.SubprocessError, ValueError) as err:
            # An unreadable graph provides no evidence of a disconnect.
            missing_since = None
            if str(err) != last_error:
                last_error = str(err)
                print(last_error, file=sys.stderr, flush=True)
            time.sleep(1)
            continue
        now = time.monotonic()
        try:
            if connected:
                missing_since = None
                locked = False
                if not seen:
                    SESSION.touch()
                    seen = True
                    refresh_at = 0
                    print("检测到 UU 画面连接", flush=True)
                if now >= refresh_at:
                    blackout("all", AUTO_STATE, refresh=True)
                    refresh_at = now + 8
            elif seen:
                if missing_since is None:
                    missing_since = now
                elif now - missing_since >= 3:
                    if not locked:
                        lock_desktop()
                        locked = True
                    # Lock confirmation can take several seconds. A new call may
                    # have started in the meantime.
                    if uu_connected():
                        locked = False
                        missing_since = None
                        refresh_at = 0
                        continue
                    restore(AUTO_STATE, defer_unplugged=True)
                    SESSION.unlink(missing_ok=True)
                    seen = locked = False
                    missing_since = None
                    refresh_at = 0
                    print("远程已结束，当前连接的显示器已恢复", flush=True)
            elif AUTO_STATE.exists() and now >= refresh_at:
                # A display unplugged during the call can now be restored.
                restore(AUTO_STATE, defer_unplugged=True)
                refresh_at = now + 8
            last_error = None
        except (GLib.Error, OSError, RuntimeError, ValueError, subprocess.SubprocessError) as err:
            if str(err) != last_error:
                last_error = str(err)
                print(last_error, file=sys.stderr, flush=True)
        time.sleep(1)


def start(target, seconds):
    if auto_running():
        raise RuntimeError("请先停用自动联动，再使用手动计时")
    if STATE.exists():
        raise RuntimeError("请先恢复当前显示器设置")
    ERROR.unlink(missing_ok=True)
    # A separate user service restores the snapshot even if the UI or worker exits.
    run_command([
        "systemd-run", "--user", "--quiet", "--collect", f"--unit={UNIT}",
        "--property=Type=exec", f"--property=RuntimeMaxSec={seconds + 15}",
        f'--property=ExecStopPost=/usr/bin/python3 "{SCRIPT}" restore',
        "/usr/bin/python3", str(SCRIPT), "worker", target, str(seconds),
    ])


def window():
    import gi
    gi.require_version("Gtk", "4.0")
    from gi.repository import Gtk

    app = Gtk.Application(application_id="local.displayprivacy.Control")

    def activate(application):
        if application.get_active_window():
            application.get_active_window().present()
            return
        win = Gtk.ApplicationWindow(application=application, title="本地屏幕防窥")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        for edge in ("top", "bottom", "start", "end"):
            getattr(box, f"set_margin_{edge}")(16)
        status = Gtk.Label(label="", wrap=True)
        buttons = []

        def request(button, target, seconds):
            try:
                if target == "enable" or target == "disable":
                    run_command(["systemctl", "--user", target, "--now", AUTO_UNIT])
                    status.set_text("已启用自动联动" if target == "enable" else "已停用自动联动")
                elif target == "restore":
                    if is_running():
                        run_command(["systemctl", "--user", "stop", UNIT])
                    if STATE.exists():
                        restore()
                    status.set_text("已恢复")
                else:
                    start(target, seconds)
                    status.set_text("已启动，计时结束后自动恢复")
            except (OSError, RuntimeError, GLib.Error, ValueError) as err:
                status.set_text(str(err))

        def is_running():
            state = subprocess.run(
                ["systemctl", "--user", "show", UNIT, "--property=ActiveState", "--value"],
                capture_output=True, text=True,
            ).stdout.strip()
            return state in {"activating", "active", "deactivating", "reloading"}

        def refresh():
            active = is_running()
            automatic = auto_running()
            pending = STATE.exists()
            for button, target in buttons:
                if target == "enable":
                    sensitive = not automatic and not active and not pending
                elif target == "disable":
                    sensitive = automatic
                elif target == "restore":
                    sensitive = active or pending
                else:
                    sensitive = not (active or pending or automatic)
                button.set_sensitive(sensitive)
            if not active and status.get_text() == "已启动，计时结束后自动恢复":
                if ERROR.is_file():
                    status.set_text(ERROR.read_text())
                elif pending:
                    status.set_text("请点“立即恢复”重试恢复")
                else:
                    status.set_text("操作已结束，屏幕已回到原设置")
            return True

        for label, target, seconds in [
            ("启用自动联动 · 登录时启动", "enable", 0),
            ("停用自动联动并恢复显示器", "disable", 0),
            ("测试副屏 · 5 秒", "secondary", 5),
            ("测试所有屏幕 · 10 秒", "all", 10),
            ("所有屏幕防窥 · 15 分钟", "all", 900),
            ("立即恢复", "restore", 0),
        ]:
            button = Gtk.Button(label=label)
            button.connect("clicked", request, target, seconds)
            buttons.append((button, target))
            box.append(button)
        box.append(status)
        win.set_child(box)
        win.set_default_size(400, -1)
        win.present()
        refresh()
        timer = GLib.timeout_add_seconds(1, refresh)
        win.connect("destroy", lambda *_: GLib.source_remove(timer))

    app.connect("activate", activate)
    return app.run([])


if __name__ == "__main__":
    os.umask(0o077)
    args = sys.argv[1:]
    if args == ["restore"]:
        restore()
    elif args == ["auto"]:
        watch_sessions()
    elif args == ["auto-stop"]:
        if os.environ.get("SERVICE_RESULT") == "success":
            restore(AUTO_STATE, defer_unplugged=True)
            SESSION.unlink(missing_ok=True)
    elif len(args) == 3 and args[0] == "worker" and args[1] in {"secondary", "all"}:
        try:
            blackout(args[1])
            time.sleep(int(args[2]))
        except (GLib.Error, OSError, RuntimeError, ValueError) as err:
            ERROR.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            ERROR.write_text(str(err))
            raise
    elif not args:
        sys.exit(window())
    else:
        sys.exit("无效参数")
