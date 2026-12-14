# UU 远程双屏防窥

这是一个在被控电脑上运行的 systemd 用户服务。登录 GNOME 桌面后，服务会在后台等待 UU 远程连接。

- **连接时**，服务从 PipeWire 检测到 UU 的画面采集流，保存所有活动显示器的原始色表，然后把本地显示输出调成全黑。
- **断开时**，最后一个 UU 采集流持续消失约 3 秒后，服务请求 GNOME 锁屏。确认桌面已锁定后，才恢复显示器的原始色表。

运行环境为 GNOME、Wayland、PipeWire 和支持读写 Gamma 色表的显示驱动。开发机使用双 HDMI 显示器，已核对两个输出的全黑色表、锁屏确认和原始色表恢复记录。控制端的实际画面需在控制端确认。

## 安装并启用

在被控电脑上登录 GNOME 桌面，用当前桌面用户在仓库根目录执行以下命令。需要系统 Python 3、PyGObject（Ubuntu 包名 `python3-gi`）和 `pw-dump`（`pipewire-bin`）。可选的手动控制窗口另外需要 `gir1.2-gtk-4.0`。

```sh
install -Dm755 uu-screen-privacy.py "$HOME/.local/libexec/uu-screen-privacy.py"
install -Dm644 uu-session-privacy.service \
  "${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/uu-session-privacy.service"
systemctl --user daemon-reload
systemctl --user enable --now uu-session-privacy.service
```

安装后立即生效，以后每次登录图形桌面都会自动启动。进程异常退出时，systemd 会在 2 秒后尝试重启。

## 查看状态

```sh
systemctl --user is-enabled uu-session-privacy.service
systemctl --user is-active uu-session-privacy.service
journalctl --user -u uu-session-privacy.service -b
```

前两条命令应分别输出 `enabled` 和 `active`。日志记录连接、各显示器的色表读回结果和锁屏确认。

## 停用

```sh
systemctl --user disable --now uu-session-privacy.service
```

正常停止服务会恢复当前已连接显示器的原始色表。

## 运行测试

```sh
/usr/bin/python3 -m unittest discover -s tests -v
```

测试使用模拟的采集流、显示器和锁屏接口，覆盖连接中断、锁屏重试、重连和显示器热插拔。
