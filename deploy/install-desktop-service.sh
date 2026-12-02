#!/usr/bin/env bash
# Install the authenticated backend as the SSH user, only after checking this specific local listener.
set -euo pipefail
umask 077
bind_address=$1
listen_port=$2
nonce=$3
revision=$4
[[ $nonce =~ ^[0-9a-f]{32}$ && $revision =~ ^[0-9a-f]{40}$ ]] || exit 2
[[ $listen_port =~ ^[0-9]{1,5}$ ]] && (( listen_port >= 1024 && listen_port <= 65535 )) || exit 2
say() { printf '%s\n' "$*"; }
die() { say "$*" >&2; exit 1; }
(( EUID != 0 )) || die "请用普通 SSH 用户连接，服务不会以 root 身份运行。"
command -v python3 >/dev/null || die "自动部署需要 Python 3.10+、Debian/Ubuntu 和 systemd。"

probe() {
  python3 - "${1:-$bind_address}" "${2:-$listen_port}" <<'PY'
import ipaddress, json, socket, sys, urllib.error, urllib.request
ip=ipaddress.ip_address(sys.argv[1])
port=int(sys.argv[2])
if not (ip.is_loopback or ip.is_private or ip in ipaddress.ip_network("100.64.0.0/10")) or ip.is_unspecified or ip.is_multicast:
    sys.exit("请选择本机私网或回环地址")
family=socket.AF_INET6 if ip.version == 6 else socket.AF_INET
with socket.socket(family) as s:
    s.bind((str(ip),0))  # Prove that the selected address is on this particular SSH host.
try:
    with socket.create_connection((str(ip),port),timeout=2):
        pass
except ConnectionRefusedError:
    sys.exit(10)
origin="http://"+("["+str(ip)+"]" if ip.version==6 else str(ip))+":"+str(port)
client=urllib.request.build_opener(urllib.request.ProxyHandler({}))
try:
    with client.open(origin+"/api/config",timeout=3) as res:
        cfg=json.load(res)
    if isinstance(cfg.get("types"),dict) and isinstance(cfg.get("defaultDir"),str):
        sys.exit(0)
except urllib.error.HTTPError as exc:
    try:
        if exc.code==401 and json.load(exc).get("detail")=="bad or missing token":
            sys.exit(0)
    except ValueError:
        pass
except (OSError, ValueError):
    pass
sys.exit(11)
PY
}
base="$HOME/.local/share/easy-vibe-desktop-service"
conf="$HOME/.config/easy-vibe-desktop"
unitdir="$HOME/.config/systemd/user"
unit="$unitdir/easy-vibe-desktop.service"
export XDG_RUNTIME_DIR="/run/user/$(id -u)"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"

inspect_host() {
  local result other existing scope state file
  result=0; probe || result=$?
  case "$result" in
    0) say "Easy 服务已存在，继续使用原令牌。"; say "EV_EXISTS_$nonce"; exit 0 ;;
    10) ;;
    11) die "所选端口已有其他服务，已停止部署。" ;;
    *) die "无法验证目标主机的监听地址。请核对 SSH 主机和监听 IP。" ;;
  esac


  # First check loopback on the same port. Existing deployments often listen only there behind a tunnel.
  if [[ "$bind_address" != "127.0.0.1" && "$bind_address" != "::1" ]]; then
    if probe 127.0.0.1 "$listen_port"; then
      say "已有 Easy 服务监听 127.0.0.1:$listen_port。请连接现有隧道或调整已有服务的访问入口。"
      say "EV_ELSEWHERE_$nonce"
      exit 0
    fi
  fi
  # Identify this user's actual uvicorn process by its entry point and project source.
  # No token, process environment or unrelated listening ports are read.
  other=$(python3 - <<'PY'
import os
from pathlib import Path
for proc in Path("/proc").glob("[0-9]*"):
    try:
        if proc.stat().st_uid != os.getuid():
            continue
        args=[os.fsdecode(arg) for arg in (proc/"cmdline").read_bytes().split(b"\0") if arg]
        if "backend.main:app" not in args or not any(Path(arg).name=="uvicorn" for arg in args):
            continue
        with (proc/"cwd"/"backend"/"main.py").open("rb") as stream:
            signature=stream.read(256*1024)
        if b"Web CC Terminal" not in signature or b"cc_web_token" not in signature:
            continue
        def option(name, default):
            for i, arg in enumerate(args):
                if arg==name and i+1<len(args):
                    return args[i+1]
                if arg.startswith(name+"="):
                    return arg.split("=",1)[1]
            return default
        # Emit only a numeric PID and port, never arbitrary terminal text from argv.
        port=option("--port","8000")
        print("PID "+proc.name+(" / port "+port if port.isdecimal() else ""))
        break
    except (OSError, ValueError):
        continue
PY
  )
  if [[ -n "$other" ]]; then
    say "此 SSH 用户已有 Easy 后端（$other）。请核对现有监听与隧道映射；没有创建第二套服务。"
    say "EV_ELSEWHERE_$nonce"
    exit 0
  fi
  # Existing units may be stopped, masked, or installed outside the user's unit directory.
  for existing in easy-web-vibecoding.service easy-vibe-desktop.service; do
    for scope in --user --system; do
      state=$(systemctl "$scope" show "$existing" --property=LoadState --value 2>/dev/null || true)
      if [[ -n "$state" && "$state" != not-found ]]; then
        say "已安装 $existing ($scope)。请检查此服务的状态与监听端口。"
        say "EV_ELSEWHERE_$nonce"
        exit 0
      fi
    done
    for file in "$unitdir/$existing" "/etc/systemd/system/$existing" "/etc/systemd/user/$existing" "/usr/lib/systemd/system/$existing" "/usr/lib/systemd/user/$existing"; do
      if [[ -e "$file" || -L "$file" ]]; then
        say "已发现服务文件 $file。请检查其配置与运行状态。"
        say "EV_ELSEWHERE_$nonce"
        exit 0
      fi
    done
  done
  if [[ -e "$base" && ! -f "$base/managed-by-easy-vibe" ]]; then die "安装目录已被其他内容使用。"; fi
  if [[ -e "$conf/env" && ! -f "$base/managed-by-easy-vibe" ]]; then die "已有其他服务凭据。"; fi
  if [[ -f "$base/listener" ]] && [[ "$(cat "$base/listener")" != "$bind_address $listen_port" ]]; then
    die "已有桌面管理的服务使用其他监听地址或端口，请核对原配置。"
  fi
}

inspect_host
[[ -e /etc/debian_version && -d /run/systemd/system ]] || die "此自动安装器支持使用 systemd 的 Debian/Ubuntu。"
for program in sudo systemctl loginctl flock; do command -v "$program" >/dev/null || die "缺少 $program"; done
python3 -c 'import sys;sys.exit(sys.version_info < (3,10))' || die "需要 Python 3.10 或更新版本。"

say "源站未发现 Easy 服务。点击终端工具栏的「确认部署」或输入 INSTALL 继续，直接回车可退出。"
say "EV_MISSING_$nonce"
IFS= read -r decision || exit 0
[[ "$decision" == INSTALL ]] || { say "检测结束。"; exit 0; }
say "EV_CONFIRMED_$nonce"
# Serialize installers before touching managed files or requesting sudo. Recheck
# because a service may have appeared while this user was deciding.
exec 9<"$HOME"
flock -n 9 || die "此账户已有部署正在进行，请稍后重新检测。"
inspect_host
say "即将在 $(hostname) 上以 $(id -un) 运行服务，监听 $bind_address:$listen_port。"
say "sudo 用于系统依赖和允许用户服务在退出 SSH 后继续运行。"
sudo -v || die "sudo 未授权，部署已停止。"
mkdir -p "$base" "$conf" "$unitdir"
touch "$base/managed-by-easy-vibe"
missing=()
for package in git python3-venv tmux ca-certificates; do
  if ! dpkg-query -W -f='${Status}' "$package" 2>/dev/null | grep -Fxq 'install ok installed'; then missing+=("$package"); fi
done
if (( ${#missing[@]} )); then
  sudo apt-get -o Acquire::Retries=3 update
  sudo apt-get -o Acquire::Retries=3 install -y --no-install-recommends "${missing[@]}"
fi
sudo loginctl enable-linger "$(id -un)"
if ! systemctl --user show-environment >/dev/null 2>&1; then
  sudo systemctl start "user@$(id -u).service"
fi
systemctl --user show-environment >/dev/null || die "用户 systemd 管理器不可用。"

source_dir="$base/source-$revision"
if [[ ! -d "$source_dir" ]]; then
  stage=$(mktemp -d "$base/checkout.XXXXXXXX")
  git -C "$stage" init -q
  git -C "$stage" fetch -q --depth=1 https://github.com/DarranLiu/Easy-Web-Vibecoding.git "$revision"
  git -C "$stage" checkout -q --detach FETCH_HEAD
  [[ "$(git -C "$stage" rev-parse HEAD)" == "$revision" ]] || die "服务端源码校验失败。"
  mv -T "$stage" "$source_dir"
fi
[[ "$(git -C "$source_dir" rev-parse HEAD)" == "$revision" ]] || die "服务端源码版本发生变化。"
if [[ ! -x "$base/venv/bin/python" ]]; then python3 -m venv "$base/venv"; fi
"$base/venv/bin/python" -m pip --disable-pip-version-check install -q -r "$source_dir/backend/requirements.txt"

fresh=0
if [[ ! -s "$conf/env" ]]; then
  # Turn off TTY echo before asking the desktop to send this new service's random token over SSH.
  [[ -t 0 ]] || die "写入令牌需要交互式 SSH 终端。"
  trap 'stty echo 2>/dev/null || true' EXIT
  stty -echo
  say "EV_TOKEN_$nonce"
  IFS= read -r service_token
  stty echo
  trap - EXIT
  [[ $service_token =~ ^[0-9a-f]{64}$ ]] || die "服务凭据传输失败。"
  env_file=$(mktemp "$conf/env.XXXXXXXX")
  printf 'CC_WEB_AUTH=1\nCC_WEB_TOKEN=%s\n' "$service_token" > "$env_file"
  unset service_token
  mv -T "$env_file" "$conf/env"
  fresh=1
fi
chmod 600 "$conf/env"
printf '%s %s\n' "$bind_address" "$listen_port" > "$base/listener"
temp_unit=$(mktemp "$unitdir/easy-vibe.XXXXXXXX")
cat > "$temp_unit" <<UNIT
# Managed by Easy Vibe Desktop
[Unit]
Description=Easy Vibe Desktop backend for %u
After=network.target
[Service]
Type=simple
WorkingDirectory=%h/.local/share/easy-vibe-desktop-service/source-$revision
EnvironmentFile=%h/.config/easy-vibe-desktop/env
Environment="PATH=%h/.local/bin:/usr/local/bin:/usr/bin:/bin"
ExecStart="%h/.local/share/easy-vibe-desktop-service/venv/bin/python" -m uvicorn backend.main:app --host $bind_address --port $listen_port --no-access-log
Restart=on-failure
RestartSec=3
KillMode=process
UMask=0077
[Install]
WantedBy=default.target
UNIT
mv -T "$temp_unit" "$unit"
systemctl --user daemon-reload
systemctl --user enable --now easy-vibe-desktop.service
for unused in {1..25}; do
  if probe; then
    say "服务已就绪。私有凭据文件：~/.config/easy-vibe-desktop/env"
    if (( fresh )); then say "EV_INSTALLED_$nonce"; else say "EV_EXISTS_$nonce"; fi
    exit 0
  fi
  sleep 1
done
die "服务未就绪。可执行 systemctl --user status easy-vibe-desktop.service 查看状态。"
