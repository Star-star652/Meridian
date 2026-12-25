#!/bin/bash
# Hardware launcher. Requires explicit opt-in for any active control mode.
set -eu
# Public tree: double-clicks must never start a hardware session.
if [[ "$#" != 1 || ( "$1" != "--preview" && "$1" != "--status" && "$1" != "--stop" ) ]]; then
    if [[ "${MERIDIAN_HARDWARE_OPT_IN:-}" != "1" ]]; then
        echo "Hardware launcher disabled in the public tree. See docs/DEPLOYMENT.md. Use --preview for a dry run." >&2
        exit 2
    fi
fi
if [[ $# -eq 1 && ( "$1" == "--demo" || "$1" == "--preview" ) ]]; then
    cd "$(dirname "$0")"
    exec ../.conda-env/bin/python -B -u piper_manual_demo.py "$1"
fi
cd "$(dirname "$0")/../ambient_calendar_course"
exec ../.conda-env/bin/python -B -c '
import fcntl, io, re, select, subprocess, sys, tarfile
from pathlib import Path

ssh = ["/usr/bin/ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
       "-o", "ClearAllForwardings=yes", "-o", "ConnectTimeout=30",
       "-o", "ServerAliveInterval=5", "-o", "ServerAliveCountMax=2"]
host = "meridian-edge"
if sys.argv[1:] in (["--status"], ["--stop"]):
    control = """
        set -eu
        unit=meridian-base-receiver.service
        state=$(systemctl --user show "$unit" -p ActiveState --value)
        if test "$state" = inactive || test "$state" = failed; then
            echo "底座接收未运行。"
            exit 0
        fi
    """
    if sys.argv[1] == "--stop":
        control += """
            systemctl --user stop "$unit"
            echo "底座接收已停止。没有发失能或复位指令。"
        """
    else:
        control += """
            systemctl --user show "$unit" -p ActiveState -p StatusText -p WorkingDirectory
        """
    sys.exit(subprocess.call(ssh + ["-T", host, control]))
if sys.argv[1:] not in ([], ["--resume"], ["--init-only"], ["--init-only", "--from-standby"]):
    sys.exit("用法：Meridian-Follow.command [--demo | --preview | --resume | --init-only [--from-standby] | --status | --stop]")
resume = "--resume" in sys.argv[1:]
init_only = "--init-only" in sys.argv[1:]
from_standby = "--from-standby" in sys.argv[1:]
if not sys.stdin.isatty():
    sys.exit("请在现场 Mac 终端运行。")
scripts = Path("../scripts")
lock = (scripts / "Meridian-Follow.command").open()
try:
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    sys.exit("已有一次跟随正在运行，请先在原终端结束。")
payload = io.BytesIO()
with tarfile.open(fileobj=payload, mode="w:gz", format=tarfile.USTAR_FORMAT) as archive:
    for name in ("piper_base_follow.py", "observe_base_session.py"):
        source = scripts / name
        if source.is_symlink() or not source.is_file():
            sys.exit("缺少本机跟随脚本。")
        archive.add(source, arcname=name, recursive=False)
if resume:
    print("恢复常开接收。保持六轴原姿态，夹爪须已失能，开度不限。不使能、不归零、不驱动夹爪。",flush=True)
    print("先停止旧网页会话。新会话可直接从侧面入镜，J1 ±45°，单步最多 15°，速度设定 8%。",flush=True)
elif init_only:
    state = "六轴将从待机使能" if from_standby else "六轴保持使能"
    print(f"初始化时{state}，抬升到 J2 +20°、J3 −20°，夹爪全开后失能，保持底座角度。",flush=True)
    print("成功后 Orin 将持续等候手机跟随。J1 ±45°，单步最多 15°，速度设定 8%。",flush=True)
    print("请先结束旧网页会话。离场前用 --stop 结束接收，停止接收不等于失能。",flush=True)
else:
    print("正在连接 Orin。跟随最多三分钟，J1 ±45°，单步最多 15°，速度设定 8%。", flush=True)
    print("夹爪须已失能，开度不限。六轴失能待机时将先使能，J2 到 +20°、J3 到 −20°。已保持则跳过。",flush=True)
print("仅限夹爪空载、动作路径畅通、独占控制、人在范围外且急停可达。",flush=True)
staged = subprocess.run(ssh + ["-T", host, """
    set -eu
    umask 077
    test "$(id -u)" = 1000
    cd /run/user/1000
    test -x "$HOME/meridian/.conda-env/bin/python"
    test -f "$HOME/meridian/scripts/piper_base_demo.py"
    state=$(systemctl --user show meridian-base-receiver.service -p ActiveState --value)
    case "$state" in
        inactive|failed) ;;
        *) exit 4 ;;
    esac
    test ! -L meridian-follow
    mkdir -p meridian-follow
    cd meridian-follow
    run=$(mktemp -d "$(date -u +%Y%m%dT%H%M%SZ)-XXXXXXXX")
    tar -xzf - --no-same-owner --no-same-permissions -C "$run" piper_base_follow.py observe_base_session.py
    echo "$run"
    test -S /run/user/1000/meridian-deepseek.sock || exit 3
"""],input=payload.getvalue(),stdout=subprocess.PIPE)
run = staged.stdout.decode().strip()
if staged.returncode == 4:
    sys.exit("Orin 已有常开接收。手机可直接使用。检查用 --status，重新初始化前先用 --stop。")
if staged.returncode not in (0,3) or not re.fullmatch(r"[0-9]{8}T[0-9]{6}Z-[A-Za-z0-9]{8}",run):
    sys.exit("Orin 未连接。" if staged.returncode==255 else "本轮记录目录准备失败，无动作。")
print("本轮记录", run, flush=True)
bridge = None
try:
    if not (init_only or resume) and staged.returncode == 3:
        print("正在重连本机 DeepSeek…", flush=True)
        bridge = subprocess.Popen([sys.executable, "-B", "-m", "ambient_calendar.deepseek_link",
                                   "--app", host], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        if not select.select([bridge.stdout], [], [], 25)[0] or bridge.stdout.readline().strip()!=b"READY":
            print("模型中继未连接。仅已取得策略的网页会话可用。", flush=True)
    if not (init_only or resume):
        print("可直接从侧面入镜，连续两帧同向才跟随。镜像左侧顺时针，右侧逆时针。",flush=True)
        print("网页点「停止会话」或在终端回车可提前结束，结束后仍保持使能。",flush=True)
    session = """
        set -eu
        umask 077
        cd /run/user/1000/meridian-follow
        test -t 0 || exit 2
        exec 9<.
        flock -n 9 || { echo "另一轮跟随仍在运行，请先结束。"; exit 4; }
        cd RUN_FOLDER
        python="$HOME/meridian/.conda-env/bin/python"
        trap "touch finished" EXIT
    """
    if resume:
        session += """
        PYTHONPATH="$HOME/meridian/scripts" "$python" -B -u piper_base_follow.py --trace events.log --resume
        """
    elif init_only:
        session += """
        PYTHONPATH="$HOME/meridian/scripts" "$python" -B -u piper_base_follow.py --trace events.log --init-only --wait-after-init
        """.rstrip() + (" --from-standby" if from_standby else "") + "\n"
    else:
        session += """
        "$python" -B -u observe_base_session.py </dev/null >recorder.log 2>&1 9>&- &
        recorder=$!
        for i in $(seq 1 80); do
            test ! -f recording || break
            kill -0 "$recorder" 2>/dev/null || break
            sleep .1
        done
        if ! test -f recording || ! kill -0 "$recorder" 2>/dev/null; then
            echo "本轮记录器启动失败，无动作。"
            tail -n 2 recorder.log
            exit 5
        fi
        PYTHONPATH="$HOME/meridian/scripts" "$python" -B -u piper_base_follow.py --trace events.log --follow negative --camera-start --prepare-hold
    """
    sys.exit(subprocess.call(ssh+["-t",host,session.replace("RUN_FOLDER",run)]))
finally:
    if bridge:
        bridge.stdin.close()
        try: bridge.wait(timeout=6)
        except subprocess.TimeoutExpired: bridge.terminate()
' "$@"
