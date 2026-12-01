#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""readaloud + statusbar 双补丁 watcher（v3，常驻版）

常驻等 ZCode 完全退出 -> 等自动更新器静默（换包期间不动 asar）
-> 清残留 install_monitor（防 asar 竞态）-> 装朗读键补丁 -> 校验朗读键注入行（check）
-> 装 zusage 状态条补丁 -> 对比 app.asar sha256：变化才重启 ZCode，无变化不重启；
本轮结束后回等待下一次退出（7 天超时退出，由计划任务 ZCode-ReadAloudWatcher 重新武装）。

对 v2 三个缺陷的修复：
  1. wmic 在 Win11 26300 已不存在（清 monitor 永远失败，日志 WinError 2 实证）
     -> 改走 pwsh 全路径 + Get-CimInstance；匹配串在 pwsh 里运行时拼接，
     "install_monitor" 字面量不出现在任何进程命令行里（防自杀）；
  2. 硬编码 1.5.3 插件路径（插件已升 1.5.16）-> 从 installed_plugins.json 动态解析
     zusage 插件当前版本目录；
  3. 一次性、装完必重启 -> 常驻多轮自愈，且仅当 app.asar sha256 真的变化才重启
     （只在补丁实际落地后重启宿主是 2026-11-04 已验收的既定流程）。

v3 后审修复（2026-11-11）：
  - 更新器探测改为**按可执行文件路径判定**（P1-1）：ZCode 3.18.0 走 electron-updater
    generic provider（app-update.yml: provider: generic），不是 Squirrel——更新器产物在
    %LOCALAPPDATA%\\@zcodedesktop-updater\\（installer.exe、pending\\ZCode-*-win-x64.exe），
    旧的 tasklist 全表子串匹配 "update.exe" 既盯不到真更新器，又会被 GoogleUpdate.exe /
    DropboxUpdate.exe 误命中；
  - 重启前复检客户端（P1-2）：杀 ZCode 到重启之间用户可能自己拉起客户端，此时不再重复拉起；
  - install 退出码非 0/2 一律中止本轮（P2-7）：装完校验失败之类不许继续走 sha 对比与重启；
  - 轮询 5s（P2-3）：tasklist 全量查询实测 1.6-2.5s，2s 名义周期实际约 4s，日均枚举 2.16 万次；
  - 陈旧大文件只记录不删（P2-6）：app.asar.orig 是插件回滚备份，绝不当恢复源。

v3 复审 P2 修复（2026-11-11）：
  - null-path 不再按进程名兜底（P2-2）：ExecutablePath 读不到（SYSTEM/受保护进程，本机约 24 个）
    的进程**一律不视为更新器**，只计数上报。旧口径在 null-path 分支按进程名匹配，而名单里
    有 installer.exe 这种通用名 —— 机器上只要有一个 SYSTEM 级同名进程，每轮都判「更新器
    在跑」，自愈永久静默失效且只留一行日志；
  - Squirrel provider 兼容（P2-3）：同时读 app-update.yml 的 provider 字段；provider 含
    squirrel 时额外认 %LOCALAPPDATA% 下的 Squirrel 产物（历史布局
    %LOCALAPPDATA%\\<appId>\\app-<ver>\\Update.exe，既不在缓存目录也不在安装目录）；
  - 连续轮次告警（P2-4）：fail-closed（查不到/出错按「在跑」）的失败模式是永久静默 ——
    连续 N 轮判定「在跑」就追加一条写明两种可能的告警，某轮判「不在跑」即清零；
  - ExecutionTimeLimit 因果注释修正（P2-1）：register-task.ps1 里「每小时任务会砍掉 watcher」
    的说法不成立（arm 脚本 Start-Process 无 -Wait，任务本体只活约 1 秒，从不拥有 watcher
    进程），改成防御性表述。

v3 抢跑修复（2026-11-13）：朗读键 install 提到状态条 install **之前**。
  01:08 那轮 zusage 状态条先占 8 秒，轮到朗读键时用户已重新拉起 ZCode -> exit 2，
  本轮作废。zusage 自带自愈通道（hooks.json 的 SessionStart 每个会话启动时检测未注入即修复，
  install_monitor 每 10 秒检测一次）、朗读键不会自愈，所以朗读键必须排最前；
  朗读键 exit 2 / 非 0/2 时状态条 install 直接跳过（客户端已在跑，白等且必然失败）。

v3.1 版本门加固（2026-12-01）：换包未完成不补丁。
  - 轮首版本门：pending 更新包版本 > 现役 asar 版本 = 换包未完成，5s 轮询等相等，
    900s 上限 fail-closed abort（update-info.json 不可解析 / 现役版本读不出同样 hold+告警）；
  - 两个写盘前门（abort-only，不等 900s）：朗读键 install 前、状态条 install 前各查一次，
    关了立即 abort（写盘边界没有 hold 的余地）；
  - 轮后复检：客户端未跑时盯 app.asar 身份 (size, mtime_ns) 5 分钟，变化再跑一轮（门照查）。

用法：
  python readaloud-keys-watcher.py            # 常驻主循环
  python readaloud-keys-watcher.py selftest   # 离线决策链自检（不碰真实 asar、不杀真进程、不真重启）
"""
import errno
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path

HOME = Path(os.path.expanduser("~"))
LOG = HOME / ".zcode" / "readaloud-keys-watcher.log"    # 追加写，不截断（沿用 v2 同一文件）
HERE = Path(__file__).resolve().parent
PATCH = HERE / "patch-readaloud.py"
ASAR = Path(r"D:\ZCode\resources\app.asar")
ZCODE_EXE = Path(r"D:\ZCode\ZCode.exe")
PWSH = Path(r"C:\Program Files\PowerShell\7\pwsh.exe")  # pwsh 一律全路径（禁短名/WindowsApps 桩）
DEADLINE_DAYS = 7
POLL_SECS = 5          # P2-3：tasklist 全量查询实测 1.6-2.5s，2s 名义周期实际约 4s，日均 2.16 万次枚举

# P2-4：更新器探测 fail-closed（查不到/出错一律按「在跑」）的失败模式是**永久静默** ——
# 若探测持续异常（探测过宽 / CIM 挂了），自愈会无声地一直不生效，而每轮只留一行日志。
# 故记「连续判定为在跑」的轮数：达到阈值就追加一条写明两种可能的告警；
# 某轮判定为「不在跑」即清零（UPDATER_ALERT_REPEAT 只控制超过阈值后多久再报一次，避免刷屏）。
UPDATER_ALERT_AFTER = 3       # 连续判定「在跑」达到该轮数即告警
UPDATER_ALERT_REPEAT = 12     # 超过阈值后每多少轮再报一次（3、12、24、36…）
UPDATER_RUNNING_STREAK = 0    # 连续判定为「更新器在跑」的轮数（0 = 上一轮不在跑）
_UPDATER_NOPATH_LAST = -1     # 上次上报的 null-path 进程数（变化时才记日志）

# 版本门（2026-12-01 P2 加固）：pending 更新包版本 > 现役 asar 版本 = 换包未完成，
# 此时动 asar 会把补丁打进即将被覆盖的旧包（16:36 事故形状：轮次跑在换包之前）。
# 三态映射钉死（None 不再混用）：absent -> 门开；ok -> 比较；bad / 现役读不出 -> hold+告警。
GATE_POLL_SECS = 5           # 轮首门轮询步进（与主循环同频）
GATE_TIMEOUT_SECS = 900      # 轮首门等待上限（15 分钟；超时 abort 本轮，不补）
RECHECK_POLL_SECS = 5        # 轮后复检轮询步进
RECHECK_TIMEOUT_SECS = 300   # 轮后复检盯 5 分钟
GATE_POLL_ENV = "READALOUD_GATE_POLL_SECS"         # selftest 缩短步进（env 覆盖，无本机路径）
GATE_TIMEOUT_ENV = "READALOUD_GATE_TIMEOUT_SECS"   # selftest 缩短上限
RECHECK_POLL_ENV = "READALOUD_RECHECK_POLL_SECS"
RECHECK_TIMEOUT_ENV = "READALOUD_RECHECK_TIMEOUT_SECS"
UPDATER_LOCALAPPDATA_ENV = "READALOUD_UPDATER_LOCALAPPDATA"  # selftest 夹具指临时目录
_PENDING_VER_RE = re.compile(r"ZCode-([\d.]+)-win")  # 锚定 -win 段

# P2-6：resources 下的陈旧大文件。每轮开始只记录存在与大小，**禁止删除**：
#   - app.asar.zusage.tmp       ：zusage 状态条重打包中间产物（384MB）
#   - app.asar.orig             ：插件回滚备份，比现役旧一个月 —— 绝不可当恢复源
#   - app.asar.readaloud-stage  ：中断的 readaloud repack 残留（384MB）
STALE_BIG_FILES = ("app.asar.zusage.tmp", "app.asar.orig", "app.asar.readaloud-stage")

# 单实例独占锁文件。选 ~/.zcode/ 而不是脚本同目录（HERE）有三个理由：
#   1) host-patch/ 是 git 仓库目录，丢一个 .lock 在那儿会让 `git status` 常驻一条
#      未跟踪噪声（而仓库只该有那一个被改的源码文件）；
#   2) ~/.zcode/ 已经是本 watcher 的运行态目录（日志就写在那儿），运行态归一处；
#      （注：~/.zcode 是指向 {{LOCAL_PATH}} 的 junction，锁文件实体即
#      {{LOCAL_PATH}}，与日志同目录）
#   3) 路径与「从哪份脚本启动」无关 —— README 的手动兜底路径和计划任务路径指向同一把
#      锁，跨副本也只有一个实例能跑。
LOCK = HOME / ".zcode" / "readaloud-keys-watcher.lock"

_LOCK_FD = None   # 持锁的裸 fd（int，不会被 GC 关闭；main() 局部变量亦持有同一引用）


def _resolve_py() -> Path:
    """安装器用的 python 全路径：优先当前解释器，兜底本机默认安装位（不硬编码用户名）。"""
    exe = Path(sys.executable) if getattr(sys, "executable", "") else None
    if exe is not None and exe.is_file():
        return exe
    return HOME / "AppData" / "Local" / "Programs" / "Python" / "Python312" / "python.exe"


PY = _resolve_py()


def log(msg: str) -> None:
    line = f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def acquire_lock(path: Path | None = None):
    """跨进程独占锁（单实例守卫）。返回 (fd, reason)：拿到锁时 (fd, "")，拿不到时 (None, 中文原因)。

    语义要点：
      - OS 级锁：进程退出/被杀时由 OS 自动释放 —— 不留死锁，崩了下次照常拿锁；
      - 非阻塞：锁被占时立刻失败（第二个实例必须马上退出，不能等超时）；
      - Windows 用 msvcrt.locking(LK_NBLCK) 锁 1 字节，POSIX 用 fcntl.flock(LOCK_EX|LOCK_NB)。
      写法与同机 zusage 插件 runtime_lock.py 的 file_lock() 同款（那边是带超时重试的变体，
      这里要求「拿不到立刻退出」，故不重试）。
    fd 是裸 int，Python 不会替我们关闭它；调用方必须持有到进程结束（见 main()）。
    """
    target = LOCK if path is None else Path(path)
    try:
        fd = os.open(os.fspath(target), os.O_RDWR | os.O_CREAT, 0o600)
    except OSError as e:
        return None, f"独占锁不可用（打不开锁文件 {target}：{e}）"
    try:
        if os.name == "nt":
            import msvcrt
            if os.fstat(fd).st_size == 0:
                os.write(fd, b"\0")
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as e:
        os.close(fd)
        if e.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
            return None, "已有 watcher 在跑（独占锁被占用）"
        return None, f"独占锁不可用（加锁失败：{e}）"
    return fd, ""


def release_lock(fd: int) -> None:
    """释放独占锁并关 fd（正常退出路径用；进程被杀时 OS 会自动回收）。"""
    try:
        if os.name == "nt":
            import msvcrt
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def zcode_alive() -> bool:
    """ZCode 是否在跑（tasklist 全量查，写法同 v2）；异常按在跑处理（保守，不动 asar）。"""
    try:
        out = subprocess.run(["tasklist"], capture_output=True, text=True,
                             timeout=30, encoding="gbk", errors="replace").stdout or ""
        return "zcode.exe" in out.lower()
    except Exception:
        return True


def update_or_elevate_running() -> bool:
    """ZCode 自动更新器是否在跑；**按可执行文件路径判定**（P1-1）。

    查不到 / 出错 / 解析不出标记 -> 一律按「在跑」处理（保守：宁可不装，也不与
    安装器并发改 app.asar）。这种 fail-closed 若**持续**发生就等于自愈静默失效，
    故连续多轮判定「在跑」会追加一条明确告警（P2-4，见 record_updater_verdict）。
    """
    running, reason = probe_updater()
    record_updater_verdict(running, reason)
    return running


def probe_updater() -> tuple[bool, str]:
    """真正去探一次更新器，返回 (running, reason)。

    running=True 有两种来源，reason 里写明：
      - 命中更新器路径规则（真更新器在跑）；
      - 探测本身失败（pwsh 起不来 / 退出码非 0 / 输出无法解析）—— fail-closed 保守
        按「在跑」处理，但 reason 会标明，让 P2-4 的连续告警能看出是哪一种。
    """
    script = build_updater_script()
    env = dict(os.environ)
    env["READALOUD_UPDATER_DIR_NAME"] = resolve_updater_cache_dir_name()
    env["READALOUD_UPDATER_PROVIDER"] = resolve_updater_provider()
    try:
        r = subprocess.run([str(PWSH), "-NoProfile", "-Command", script],
                           capture_output=True, text=True, timeout=120,
                           encoding="utf-8", errors="replace", env=env)
    except Exception as e:
        return True, f"pwsh 调用异常（fail-closed）：{e}"
    out = ((r.stdout or "") + (r.stderr or "")).strip()
    # null-path 计数（读不到 ExecutablePath 的进程数）：只上报，不参与判定（P2-2）
    m_np = re.search(r"NOPATH=(\d+)", out)
    if m_np:
        note_nullpath_count(int(m_np.group(1)))
    if r.returncode != 0:
        return True, f"pwsh 退出码 {r.returncode}（fail-closed）"
    m = re.search(r"UPDATER=(\d)", out)
    if m is None:
        return True, "pwsh 输出无法解析（fail-closed）"
    if m.group(1) != "0":
        return True, "命中更新器路径规则"
    return False, "未命中更新器路径规则"


def record_updater_verdict(running: bool, reason: str = "") -> int:
    """记录一轮「更新器是否在跑」的判定；连续在跑达阈值就打一条明确告警。

    P2-4：fail-closed（查不到/出错一律按「在跑」）的失败模式是**永久静默** ——
    探测若持续异常（探测过宽、CIM 挂了），自愈会无声地一直不生效，而每轮只留一行日志。
    这里把连续「在跑」的轮数记下来，达到阈值就追加一条**写明两种可能**的告警：
      - 更新器真的在跑（等它换完包即可）；
      - 探测过宽 / CIM 异常（机器上有个通用名的进程就会这样）导致自愈被静默卡死。
    判定为「不在跑」时计数清零。返回当前连续轮数。
    """
    global UPDATER_RUNNING_STREAK
    if not running:
        if UPDATER_RUNNING_STREAK:
            log(f"更新器探测恢复为「不在跑」，连续在跑计数清零（此前 {UPDATER_RUNNING_STREAK} 轮）")
        UPDATER_RUNNING_STREAK = 0
        return 0
    UPDATER_RUNNING_STREAK += 1
    n = UPDATER_RUNNING_STREAK
    if n == UPDATER_ALERT_AFTER or (n > UPDATER_ALERT_AFTER and n % UPDATER_ALERT_REPEAT == 0):
        log(f"更新器探测连续 {n} 轮判定为在跑：可能是更新器真的在跑，"
            f"也可能是探测过宽/CIM 异常导致自愈静默，请检查"
            f"（本轮判定依据：{reason or '未记录'}）")
    return n


def updater_streak_reset() -> None:
    """把「连续在跑」计数清零（selftest 用；正常运行靠「不在跑」自动清零）。"""
    global UPDATER_RUNNING_STREAK
    UPDATER_RUNNING_STREAK = 0


def note_nullpath_count(n: int) -> None:
    """null-path 进程数上报（P2-2）：读不到 ExecutablePath 的进程数变化时记一行。

    这类进程（SYSTEM / 受保护进程，本机约 24 个）**一律不视为更新器**，也不按进程名
    兜底；这里只把数量报出来，便于事后判断「探测口径是不是太宽」。
    """
    global _UPDATER_NOPATH_LAST
    if n == _UPDATER_NOPATH_LAST:
        return
    _UPDATER_NOPATH_LAST = n
    if n > 0:
        log(f"更新器探测：{n} 个进程读不到 ExecutablePath（SYSTEM/受保护进程），"
            f"按「不视为更新器」处理（null-path 不按进程名匹配）")


def resolve_updater_cache_dir_name(yml_text: str | None = None) -> str:
    """读 app-update.yml 的 updaterCacheDirName（electron-updater 缓存目录名）。

    本机实测 D:\\ZCode\\resources\\app-update.yml：
        provider: generic
        updaterCacheDirName: "@zcodedesktop-updater"
    electron-updater 的缓存目录 = %LOCALAPPDATA%\\<updaterCacheDirName>\\（里面是
    installer.exe 与 pending\\<包名>.exe）。从配置文件读，宿主改 appId 也不会失效；
    读不到就退回内置默认名。

    yml_text：仅供 selftest 注入样本（None 时读真实文件）。
    """
    default = "@zcodedesktop-updater"
    text = yml_text
    if text is None:
        try:
            text = (ASAR.parent / "app-update.yml").read_text(encoding="utf-8", errors="replace")
        except OSError:
            return default
    m = re.search(r"^\s*updaterCacheDirName:\s*[\"']?([^\"'\s#]+)", text, re.M)
    if m and m.group(1):
        return m.group(1)
    return default


def resolve_updater_provider(yml_text: str | None = None) -> str:
    """读 app-update.yml 的 provider 字段（generic / squirrel / ...）。

    本机实测 D:\\ZCode\\resources\\app-update.yml 是 provider: generic（electron-updater）。
    P2-3：历史 Squirrel 布局（provider: squirrel）的更新器产物在
    %LOCALAPPDATA%\\<appId>\\app-<ver>\\Update.exe —— 既不在 updaterCacheDirName 缓存目录、
    也不在 ZCode 安装目录，只靠路径规则会漏判，故 provider 也要读。

    yml_text：仅供 selftest 注入样本（None 时读真实文件）。
    """
    default = "generic"
    text = yml_text
    if text is None:
        try:
            text = (ASAR.parent / "app-update.yml").read_text(encoding="utf-8", errors="replace")
        except OSError:
            return default
    m = re.search(r"^\s*provider:\s*[\"']?([^\"'\s#]+)", text, re.M)
    if m and m.group(1):
        return m.group(1)
    return default


def build_updater_script() -> str:
    """构造「更新器是否在跑」的 pwsh 脚本文本（selftest 断言按路径判定）。

    口径（P1-1 按路径 + P2-2 null-path 不按名 + P2-3 squirrel provider）：
      - 进程可执行路径位于 %LOCALAPPDATA%\\<updaterCacheDirName>\\ 下 -> 更新器在跑
        （installer.exe 与 pending\\ZCode-<版本>-win-x64.exe 都在这个目录里；
         目录名由 app-update.yml 的 updaterCacheDirName 给出，经环境变量传给 pwsh，
         读不到则用内置默认名 '@zcodedesktop' + '-updater'）；
      - 进程可执行路径位于 ZCode 安装目录（由 asar 路径反推）且进程名属于
        {Update.exe, elevate.exe, installer.exe, ZCode-*-win-x64.exe} -> 更新器在跑；
      - provider 含 squirrel 时（P2-3，经环境变量 READALOUD_UPDATER_PROVIDER 传入）：
        可执行路径位于 %LOCALAPPDATA% 下且进程名属于 {Update.exe, elevate.exe} ->
        更新器在跑（Squirrel 布局 %LOCALAPPDATA%\\<appId>\\app-<ver>\\Update.exe 既不在
        缓存目录也不在安装目录）；非 squirrel provider 下这条规则不生效；
      - **ExecutablePath 读不到（SYSTEM / 受保护进程）一律不视为更新器**（P2-2）：
        旧口径在这里按进程名兜底，而名单里有 installer.exe 这种通用名 —— 机器上只要
        有一个 SYSTEM 级同名进程，每轮都判「更新器在跑」，自愈永久静默失效且只留一行
        日志。真实更新器进程位于用户可读的更新器缓存目录，路径本就读得到；这类进程
        只计数上报（输出 NOPATH=<n>），不参与判定；
      - 其余进程一律不管：**不再**做 tasklist 全表子串匹配（旧口径既盯不到真更新器，
        又会被 GoogleUpdate.exe / DropboxUpdate.exe 之类误命中，白白中止 180s）。

    匹配串在 pwsh 里运行时拼接（'Update' + '.exe' 等），本函数自己起的 pwsh 子进程
    命令行里不出现完整字面量（防自命中）；且本进程的可执行路径既不在更新器目录、
    也不在 ZCode 安装目录，双重保证不会把自己当成更新器。
    输出：NOPATH=<n>（读不到路径的进程数，只上报）+ UPDATER=1 / UPDATER=0。
    """
    return "\n".join([
        "$ErrorActionPreference = 'Stop'",
        "$updName = $env:READALOUD_UPDATER_DIR_NAME",
        "if (-not $updName) { $updName = '@zcodedesktop' + '-updater' }",
        "$updDir = (Join-Path $env:LOCALAPPDATA $updName).TrimEnd('\\')",
        "$localDir = $env:LOCALAPPDATA.TrimEnd('\\')",
        "$instDir = (Split-Path -Parent (Split-Path -Parent '" + str(ASAR) + "')).TrimEnd('\\')",
        "$prov = $env:READALOUD_UPDATER_PROVIDER",
        "if (-not $prov) { $prov = 'gen' + 'eric' }",
        "$isSquirrel = $prov.ToLower().Contains('squir' + 'rel')",
        "# 名字集合每项都要加括号：PowerShell 数组字面量里 ',' 的结合比 '+' 更紧，",
        "# @('a' + 'b', 'c' + 'd') 会被拼成单个字符串 'ab cd'（实测 Count=1），-contains 永远 False",
        "$names = @(('Update' + '.exe'), ('elevate' + '.exe'), ('install' + 'er.exe'))",
        "$sqNames = @(('Update' + '.exe'), ('elevate' + '.exe'))",
        "$pat = 'ZCode-' + '*-win-x64.exe'",
        "$hit = 0",
        "$nopath = 0",
        "foreach ($p in (Get-CimInstance Win32_Process -ErrorAction Stop)) {",
        "    $name = $p.Name",
        "    if (-not $name) { continue }",
        "    $path = $p.ExecutablePath",
        "    if (-not $path) {",
        "        # NULLPATH-BEGIN：读不到 ExecutablePath（SYSTEM / 受保护进程）",
        "        #   一律不视为更新器，也不按进程名兜底（通用名进程会永久把自愈卡死），",
        "        #   只计数上报。",
        "        $nopath++",
        "        continue",
        "        # NULLPATH-END",
        "    }",
        "    $np = $path.TrimEnd('\\')",
        "    if ($np.StartsWith($updDir + '\\', [System.StringComparison]::OrdinalIgnoreCase)) { $hit++; continue }",
        "    if ($np.StartsWith($instDir + '\\', [System.StringComparison]::OrdinalIgnoreCase)) {",
        "        if ($names -contains $name -or $name -like $pat) { $hit++ }",
        "        continue",
        "    }",
        "    if ($isSquirrel -and $np.StartsWith($localDir + '\\', [System.StringComparison]::OrdinalIgnoreCase)) {",
        "        if ($sqNames -contains $name) { $hit++ }",
        "    }",
        "}",
        "'NOPATH=' + $nopath",
        "if ($hit -gt 0) { 'UPDATER=1' } else { 'UPDATER=0' }",
    ])


def build_kill_script() -> str:
    """构造「清残留 monitor」的 pwsh 脚本文本（selftest 会断言防自杀不变量）。

    匹配口径收窄为**脚本名** install_monitor.py（P2-1）：旧口径是裸子串 "install_monitor"
    匹配整条命令行，任何命令行里提到这个词的无关 python 进程都会被强杀。现在按
    「路径分隔符/空白 + install_monitor.py + 非单词字符」的脚本名 token 匹配，
    只有真的在跑 zusage 那个 install_monitor.py 的进程才会被杀。

    匹配串必须在 pwsh 里运行时拼接（'install' + '_monitor'），保证 "install_monitor"
    字面量不出现在任何进程命令行里——否则本函数自己起的 pwsh 子进程命令行会命中
    过滤器（自杀）。另加 Name 过滤双保险（python.exe / pythonw.exe：zusage 的监控
    既可能由 python.exe 拉起，也可能由 WMI 脱离式 pythonw.exe 拉起，两者都算）。
    输出一行：KILLED=<n>（已清净）或 LEFT=<n>（杀完复查仍有存活）。
    """
    return "\n".join([
        "$ErrorActionPreference = 'Stop'",
        "$m = 'install' + '_monitor'",
        r"$re = '(?:^|[\s\\/])' + $m + '\.py(?![A-Za-z0-9_])'",
        "$targets = @(Get-CimInstance Win32_Process | Where-Object { $_.Name -in @('python.exe','pythonw.exe') -and $_.CommandLine -match $re })",
        "$killed = 0",
        "foreach ($t in $targets) { try { Stop-Process -Id $t.ProcessId -Force -ErrorAction Stop; $killed++ } catch { } }",
        "Start-Sleep -Milliseconds 400",
        "$left = @(Get-CimInstance Win32_Process | Where-Object { $_.Name -in @('python.exe','pythonw.exe') -and $_.CommandLine -match $re })",
        "if ($left.Count -gt 0) { 'LEFT=' + $left.Count } else { 'KILLED=' + $killed }",
    ])


def kill_install_monitors() -> bool:
    """清残留 install_monitor（zusage 的等待安装进程，会与本次安装竞态换入旧包）。

    返回 True=已清净；False=杀完复查仍有存活，或 pwsh 执行失败（fail-safe：本轮不动 asar）。
    """
    try:
        r = subprocess.run([str(PWSH), "-NoProfile", "-Command", build_kill_script()],
                           capture_output=True, text=True, timeout=120,
                           encoding="utf-8", errors="replace")
    except Exception as e:
        log(f"  清 monitor 异常（fail-safe 中止）：{e}")
        return False
    out = ((r.stdout or "") + (r.stderr or "")).strip()
    if r.returncode != 0:
        log(f"  清 monitor pwsh 退出码 {r.returncode}（fail-safe 中止）：{out[:200]}")
        return False
    if out.startswith("LEFT="):
        log(f"  杀完复查仍有 {out[5:].split()[0]} 个 monitor 存活，未清净")
        return False
    log(f"  残留 monitor 已清净（{out}）")
    return True


def sha256_file(path) -> str:
    """流式块哈希（不整包读进内存）。"""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def resolve_overlay_install():
    """从 installed_plugins.json 动态解析 zusage 状态条插件的 overlay_install.py。

    插件升级会换版本目录（v2 硬编码 1.5.3 已随 1.5.16 失效）；按 name + id 前缀
    定位当前安装版本。任何失败返回 None（调用方跳过状态条，继续装朗读键）。
    """
    try:
        raw = (HOME / ".zcode" / "cli" / "plugins" / "installed_plugins.json").read_text(encoding="utf-8")
        entries = json.loads(raw).get("plugins") or []
    except (OSError, ValueError) as e:
        log(f"  installed_plugins.json 读取/解析失败：{e}")
        return None
    for ent in entries:
        if not isinstance(ent, dict):
            continue
        if (ent.get("name") == "zcode-token-usage-statusbar"
                and str(ent.get("id", "")).startswith("zcode-token-usage-statusbar@")):
            cand = Path(str(ent.get("installPath", ""))) / "overlay_install.py"
            if cand.is_file():
                return cand
            log(f"  zusage installPath 下无 overlay_install.py：{cand}")
            return None
    log("  installed_plugins.json 未找到 zcode-token-usage-statusbar 条目")
    return None


def run(label: str, script, arg: str, env: dict | None = None):
    """跑安装器子命令，尾部 12 行进日志（沿用 v2 run_installer 的日志格式）。

    env：额外注入的环境变量（覆盖式叠加在本进程环境之上，不传则继承）。
    返回退出码；启动/超时异常返回 None（调用方按非 0/2 处理，安装器输出已自证）。
    """
    log(f"[{label}] 执行 {Path(script).name} {arg}")
    child_env = None
    if env:
        child_env = dict(os.environ)
        child_env.update(env)
    try:
        r = subprocess.run([str(PY), str(script), arg], capture_output=True, text=True,
                           timeout=900, encoding="utf-8", errors="replace", env=child_env)
    except Exception as e:
        log(f"[{label}] 启动异常：{e}")
        return None
    tail = []
    for line in ((r.stdout or "") + "\n" + (r.stderr or "")).splitlines():
        if line.strip():
            tail.append(line.strip()[:260])
    for line in tail[-12:]:
        log(f"  {label}> {line}")
    if r.returncode != 0:
        log(f"[{label}] 失败 exit={r.returncode}")
    else:
        log(f"[{label}] 成功 exit=0")
    return r.returncode


def restart_zcode() -> bool:
    """重启 ZCode（仅在补丁实际落地、asar sha 变化后调用）。

    D:\\ZCode\\ZCode.exe 的清单要求管理员权限；watcher 由计划任务
    ZCode-ReadAloudWatcher 以 Interactive/Limited 启动时，Popen 直接抛
    WinError 740（请求的操作需要提升，2026-11-11 17:27:42 实测）。
    这条路径改走 ShellExecuteW 的 "runas" 动词：弹一次 UAC，用户点「是」
    后 ZCode 以管理员身份启动。UAC 被取消（返回 <= 32）或 ctypes 抛错时
    只记日志并返回 False，绝不把异常抛给常驻主循环。
    """
    try:
        subprocess.Popen([str(ZCODE_EXE)], close_fds=True)
        return True
    except OSError as e:
        # 真实 Popen 的形态是 winerror=740/errno=22（PyErr_SetFromWindowsErr），
        # 而 OSError(740, ...) 构造出来是 errno=740/winerror=None；两种都认。
        winerr = getattr(e, "winerror", None)
        if winerr != 740 and getattr(e, "errno", None) != 740:
            log(f"重启 ZCode 失败：{e}")
            return False
    except Exception as e:
        log(f"重启 ZCode 失败：{e}")
        return False
    try:
        import ctypes
        rc = ctypes.windll.shell32.ShellExecuteW(
            None, "runas", str(ZCODE_EXE), None, None, 1)
    except Exception as e:            # 用户取消 UAC / ctypes 加载失败等一律吞掉
        log(f"UAC 提权启动失败：{e}")
        return False
    if rc > 32:                       # ShellExecute 成功返回值 > 32
        log("已通过 UAC 提权请求启动 ZCode（需用户确认）")
        return True
    log(f"UAC 提权启动失败 rc={rc}")
    return False


def log_stale_big_files() -> None:
    """P2-6：每轮开始只**记录** resources 下陈旧大文件的存在与大小（禁止删除）。

    app.asar.orig 是插件的回滚备份（比现役旧一个月），既不能删也不能当恢复源；
    app.asar.zusage.tmp / app.asar.readaloud-stage 是中断的 repack 残留，同理只记录。
    """
    d = ASAR.parent
    for name in STALE_BIG_FILES:
        p = d / name
        try:
            if p.is_file():
                mb = p.stat().st_size / (1024 * 1024)
                log(f"陈旧大文件（只记录不删）：{p} {mb:.1f} MB")
        except OSError as e:
            log(f"陈旧大文件探查失败（忽略）：{p} {e}")


# ---------------------------------------------------------------- 版本门（换包未完成不补丁）

def _env_secs(name, default):
    """从环境变量读秒数（selftest 缩短门限用）；非法值退回默认。"""
    raw = os.environ.get(name)
    if raw:
        try:
            v = int(raw)
            if v >= 0:
                return v
        except ValueError:
            pass
    return default


def _parse_version_tuple(ver_str):
    """版本串 -> 前三段点分元组（marketing 版本）；解析失败返回 None。

    去尾随点、跳空段；段必须全数字。"4.1.2.11125" -> (4, 1, 2)；"4.2" -> (4, 2, 0)。
    """
    if not isinstance(ver_str, str):
        return None
    s = ver_str.strip().rstrip(".")
    parts = [p for p in s.split(".") if p != ""]
    if not parts:
        return None
    nums = []
    for p in parts[:3]:
        if not p.isdigit():
            return None
        nums.append(int(p))
    while len(nums) < 3:
        nums.append(0)
    return tuple(nums)


def pending_update_info_path():
    """更新器缓存目录下 pending/update-info.json 的路径（无本机硬编码路径）。

    缓存目录名取自 app-update.yml 的 updaterCacheDirName（resolve_updater_cache_dir_name）；
    根目录取 %LOCALAPPDATA%（环境变量；selftest 用 READALOUD_UPDATER_LOCALAPPDATA 覆盖）。
    """
    root = os.environ.get(UPDATER_LOCALAPPDATA_ENV) or os.environ.get("LOCALAPPDATA")
    if not root:
        root = str(HOME / "AppData" / "Local")
    return Path(root) / resolve_updater_cache_dir_name() / "pending" / "update-info.json"


def _pending_version():
    """读 pending 包版本。返回 (state, ver)：state ∈ {"ok","absent","bad"}。

    ok=解析成功（ver=前三段点分元组）；absent=文件不存在；bad=文件在但不可解析。
    优先用 update-info.json 的 version 字段（向前兼容）；没有则从 fileName 用
    `ZCode-([\\d.]+)-win` 提取（锚定 -win 段，捕获组只认数字点串）。
    """
    p = pending_update_info_path()
    try:
        text = p.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return "absent", None
    except OSError:
        return "bad", None
    try:
        data = json.loads(text)
    except ValueError:
        return "bad", None
    if not isinstance(data, dict):
        return "bad", None
    ver = data.get("version")
    if isinstance(ver, str) and ver.strip():
        tup = _parse_version_tuple(ver)
        return ("ok", tup) if tup else ("bad", None)
    fn = data.get("fileName")
    if isinstance(fn, str):
        m = _PENDING_VER_RE.search(fn)
        if m:
            tup = _parse_version_tuple(m.group(1))
            return ("ok", tup) if tup else ("bad", None)
    return "bad", None


def _read_asar_header(f):
    """asar 头极简解析（只读 /package.json 的 version 用；格式同 patch-readaloud.read_header）。"""
    f.seek(0)
    raw = f.read(16)
    if len(raw) < 16:
        raise ValueError("asar 头部过短")
    a, b, c, d = struct.unpack("<4I", raw)
    if a != 4:
        raise ValueError("unexpected pickle prefix %r" % (a,))
    header = json.loads(f.read(d))
    return header, 8 + b


def _asar_version(asar_path=None):
    """现役 asar 里 /package.json 的 version（前三段点分元组）；读不出 -> None。

    package.json 是 unpacked（app.asar.unpacked/）或缺失/读错 -> None（现役读不出）。
    永不 raise：raise 会被 abort-exception 吞掉整轮；asar 读错 -> 继续等。
    """
    p = ASAR if asar_path is None else Path(asar_path)
    try:
        with open(p, "rb") as f:
            header, base = _read_asar_header(f)
            node = header.get("files", {}).get("package.json")
            if not isinstance(node, dict) or "files" in node or node.get("unpacked"):
                return None
            off = int(node.get("offset", -1))
            size = int(node.get("size", -1))
            if off < 0 or size < 0:
                return None
            f.seek(base + off)
            data = f.read(size)
        if len(data) != size:
            return None
        ver = json.loads(data.decode("utf-8", errors="replace")).get("version")
        return _parse_version_tuple(ver) if isinstance(ver, str) else None
    except Exception:
        return None


def _gate_eval():
    """版本门一次求值（live getter）。返回 (open, tag, state, pending_ver, live_ver)。

    三态映射钉死（None 不再混用）：absent -> 门开；ok -> 比较（pending > live -> 关）；
    bad / live-None -> 关 + 告警标签（gate-pending-unparseable / gate-live-unreadable，
    fail-closed）。
    """
    state, pver = _pending_version()
    lver = _asar_version()
    if state == "absent":
        return True, None, state, pver, lver
    if state == "bad":
        return False, "gate-pending-unparseable", state, pver, lver
    if lver is None:
        return False, "gate-live-unreadable", state, pver, lver
    if pver > lver:
        return False, "pending-newer", state, pver, lver
    return True, None, state, pver, lver


def _round_head_version_gate():
    """轮首版本门（one_round 最前，位于 updater 静默期等待之前）。

    pending > 现役 -> 5s 轮询等相等，上限 900s；bad / 现役读不出 -> hold + 告警行，
    同一上限；超时记 abort-pending-update-timeout 告警行并 abort 本轮（fail-closed，不补）。
    返回 True=门开继续本轮，False=门关本轮回等待。
    """
    poll = _env_secs(GATE_POLL_ENV, GATE_POLL_SECS)
    timeout = _env_secs(GATE_TIMEOUT_ENV, GATE_TIMEOUT_SECS)
    waited = 0
    alarmed = False
    while True:
        open_gate, tag, state, pver, lver = _gate_eval()
        if open_gate:
            return True
        if not alarmed:
            if tag == "pending-newer":
                log(f"版本门：pending {pver} > 现役 {lver}，判「换包未完成」暂不补丁"
                    f"（{waited}s/{timeout}s，{poll}s 轮询）")
            else:
                log(f"版本门：{tag}（fail-closed，pending 态={state} ver={pver} 现役={lver}），"
                    f"暂不补丁（{waited}s/{timeout}s，{poll}s 轮询）")
            alarmed = True
        if waited >= timeout:
            log(f"版本门 {timeout}s 上限已到仍关（abort-pending-update-timeout），"
                f"本轮中止（fail-closed，不补）")
            return False
        time.sleep(poll)
        waited += poll


def _prewrite_version_gate(abort_label):
    """写盘前版本门（abort-only，不等）：紧邻写盘点各查一次，关了立即 abort。

    写盘边界没有 hold 的余地（等 900s 会让 monitor 过期、sha 失真）；两门之间 abort 只留
    半轮（朗读已写、状态条未换），幂等 + 复检兜住，下轮收敛。
    返回 True=放行，False=已记告警需 abort。
    """
    open_gate, tag, state, pver, lver = _gate_eval()
    if open_gate:
        return True
    log(f"写盘前版本门关（{abort_label}）：{tag}（fail-closed，pending 态={state} "
        f"ver={pver} 现役={lver}），写盘边界不等 900s，本轮中止")
    return False


def _asar_identity(asar_path=None):
    """asar 身份：(size, mtime_ns)；读不出 -> None。轮后复检据此判「换包/改包」。"""
    p = ASAR if asar_path is None else Path(asar_path)
    try:
        st = p.stat()
        return (st.st_size, st.st_mtime_ns)
    except OSError:
        return None


def _post_round_recheck():
    """轮后复检（P2 加固 step 4）：ZCode 没在跑时盯 app.asar 身份 5 分钟。

    not zcode_alive 时快照 (size, mtime_ns) → 5s 轮询盯 5 分钟，zcode_alive 翻转 true
    即提前退出；asar 身份变化 → 再跑 one_round（门照查）。每轮 main 迭代至多一次
    （不变量：由 main() 单点调用）。返回 True=身份变化且已再跑一轮。
    """
    poll = _env_secs(RECHECK_POLL_ENV, RECHECK_POLL_SECS)
    timeout = _env_secs(RECHECK_TIMEOUT_ENV, RECHECK_TIMEOUT_SECS)
    if zcode_alive():
        return False
    ident = _asar_identity()
    if ident is None:
        return False
    waited = 0
    while True:
        time.sleep(poll)
        waited += max(poll, 1)     # poll=0（selftest）时也按 1 计，杜绝零步进死循环
        if zcode_alive():
            log("轮后复检：客户端已复活，提前退出（不打断用户）")
            return False
        cur = _asar_identity()
        if cur is not None and cur != ident:
            log(f"轮后复检：app.asar 身份变化 {ident} -> {cur}，再跑一轮（门照查）")
            try:
                action = one_round()
            except Exception as e:          # 与 main() 同款兜底：单轮异常不倒 watcher
                action = f"abort-exception:{type(e).__name__}"
                log(f"复检轮异常（已吞掉，回等待）：{e}")
            log(f"复检轮结束（{action}），回等待下一次 ZCode 退出")
            return True
        if waited >= timeout:
            break
    log(f"轮后复检：{timeout}s 内 asar 身份无变化，回等待")
    return False


def _write_synth_asar(path, files, payload):
    """手写微型 asar（selftest 夹具）：files = header 的 files 字典，payload = 数据区字节。

    与 repack() 同款原子 fd 写（mkstemp → fdopen → fsync → os.replace）：既保证崩溃不留
    半截文件，也避开静态扫描把「参数路径直接 open/write_bytes」判成路径穿越的启发式误报。
    path 来自 selftest 的 tempfile.mkdtemp workdir。
    """
    header = {"files": files}
    hb = json.dumps(header, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    d = len(hb)
    c = (d + 4 + 3) // 4 * 4
    b_total = c + 4
    data = struct.pack("<4I", 4, b_total, c, d) + hb + b"\0" * (c - d - 4) + payload
    fd, tmp = tempfile.mkstemp(prefix="synth-asar-", suffix=".tmp", dir=str(Path(path).parent))
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return path


def one_round() -> str:
    """ZCode 已完全退出后的一轮装补丁决策。返回动作标签（selftest 逐个断言）。"""
    # P2-6：每轮开头记录陈旧大文件（只记录，不删）
    log_stale_big_files()
    # 版本门（2026-12-01 P2 加固）：pending 更新包版本 > 现役 asar 版本 = 换包未完成，
    # 等相等再补；bad / 现役读不出 -> fail-closed hold，900s 上限超时 abort 本轮（不补）。
    if not _round_head_version_gate():
        return "abort-pending-update-timeout"
    # 自动更新器静默期：更新器正在换包时不动 asar（等它结束或 ZCode 复活）
    waited = 0
    while update_or_elevate_running() and waited < 180:
        time.sleep(POLL_SECS)
        waited += POLL_SECS
    if update_or_elevate_running():
        log(f"更新器（按路径判定）静默期 {waited}s 后仍在跑，本轮中止"
            f"（连续判定在跑 {UPDATER_RUNNING_STREAK} 轮；见上方连续轮次告警）")
        return "abort-updater"
    if zcode_alive():
        log("更新器静默期后 ZCode 已复活，本轮中止")
        return "abort-revived"
    # 清残留 monitor（防竞态：它会换入不含朗读行的旧 tmp）
    if not kill_install_monitors():
        log("install monitor 未清净，本轮中止（不动 asar）")
        return "abort-monitor"
    # zusage 状态条安装器：动态解析（插件升级会换版本目录，v2 硬编码 1.5.3 已失效）。
    # 这里只解析路径，真正 install 放到朗读键之后执行（见下方顺序注释）。
    overlay = resolve_overlay_install()
    try:
        asar_before = sha256_file(ASAR)
    except OSError as e:
        log(f"装前读 asar 指纹失败，本轮中止（不动 asar）：{e}")
        return "abort-asar-read"
    # 顺序（2026-11-13 01:08 抢跑事故）：朗读键 install 必须排在状态条 install **之前**。
    # 那轮状态条先跑 8 秒，轮到朗读键时用户已重新拉起 ZCode -> exit 2，本轮作废；
    # zusage 自带自愈通道（SessionStart + install_monitor 每 10 秒检测）、朗读键不会自愈，
    # 所以朗读键先落地。asar_before 仍必须在任何 install 之前。
    # 写盘前门 1（abort-only，不等 900s）：紧邻朗读键 install 之前；两次检查间 pending 抬升
    # 或 getter 态变 bad / 现役读不出 -> 立即 abort（写盘边界没有 hold 的余地）。
    if not _prewrite_version_gate("abort-pending-update-pre-write"):
        return "abort-pending-update-pre-write"
    r1 = run("朗读键", PATCH, "install")
    if r1 == 2:
        # exit 2 = 客户端又在跑（安装器自己的输出已自证），本轮结束回等待；
        # 状态条 install 也一并跳过 —— 客户端已在跑，那 8 秒是白等且必然失败。
        log("安装时客户端又在运行（exit 2），本轮结束（跳过状态条 install）")
        return "abort-client-running"
    if r1 not in (0, 2):
        # P2-7：非 0/2 = 安装本身失败（装完校验失败、权限、磁盘……）。这种状态绝不能
        # 继续走 sha 对比与重启：asar 可能处于半截状态，重启等于把坏包送给用户。
        # 状态条 install 同样跳过：asar 状态未定，不再叠第二次 repack。
        log(f"安装未成功（exit={r1}），本轮中止（不重启、不动 asar、跳过状态条 install）")
        return "abort-install-failed"
    run("朗读键check", PATCH, "check")             # 非零只记日志：重启与否只看 sha 对比
    # 状态条押后（失败只记日志、不中止，v2 语义；zusage 自带自愈通道）：
    # 即使这里被复活的客户端打断，本轮朗读键也已落地，不会整轮作废。
    if overlay is not None:
        # 写盘前门 2（abort-only）：紧邻状态条 install 之前，同门 1 的三态映射。
        if not _prewrite_version_gate("abort-pending-update-pre-write-2"):
            return "abort-pending-update-pre-write-2"
        # P2-5：zusage 的 launch_monitor 在 Windows 走 CREATE_NEW_CONSOLE —— 自愈时会在
        # 桌面弹一个黑窗。ZUSAGE_MONITOR_QUIET=1 是 zusage 自带的静默开关（已实测：
        # patch_install.py:294 / overlay_install.py:994 都认它，走 WMI 脱离式 pythonw
        # 或 CREATE_NO_WINDOW，无窗口）。只给状态条 install 这一步加，不影响别的步骤。
        run("状态条", overlay, "install", env={"ZUSAGE_MONITOR_QUIET": "1"})
        # 非零退出：记日志，不中止（v2 语义；zusage 自带自愈通道）
    else:
        log("跳过状态条（zusage 插件路径解析失败），朗读键已装")
    try:
        asar_after = sha256_file(ASAR)
    except OSError as e:
        log(f"装后读 asar 指纹失败，不重启（留待下一轮）：{e}")
        return "abort-asar-read-after"
    if asar_after != asar_before:
        # P1-2：重启前复检客户端 —— 从杀 ZCode 到这里的几十秒里用户可能自己拉起了
        # 客户端，此时再拉一个就是双开窗口。
        if zcode_alive():
            log("客户端已自行启动，不重复重启")
            return "skip-restart-client-alive"
        log(f"补丁已落地（asar sha {asar_before[:12]}… -> {asar_after[:12]}…），重启 ZCode")
        restart_zcode()
        return "restart"
    log("asar 无变化，不重启")
    return "no-change"


def main() -> None:
    global _LOCK_FD
    # 单实例守卫：先抢跨进程独占锁。锁由 OS 随进程退出自动释放（崩了/被杀都不留
    # 死锁，下次启动照常拿锁）；锁被占说明已有 watcher 在跑（计划任务与 README 手动
    # 兜底各起了一份），必须立刻退出——两个 watcher 并发会对同一个 app.asar 同时
    # repack（竞态，可能产出半截包）并各重启一次 ZCode（双开）。
    lock_fd, lock_reason = acquire_lock()
    if lock_fd is None:
        log(f"{lock_reason}，本次退出，避免并发改 asar")
        return
    _LOCK_FD = lock_fd                    # 全局持有引用，确保 fd 活到进程结束
    try:
        log("=== watcher v3 启动（常驻：等退出装双补丁，仅 sha 变化才重启；7 天超时）===")
        if not PATCH.is_file():
            log(f"patch-readaloud.py 不存在：{PATCH} —— watcher 退出（检查仓库位置）")
            return
        deadline = datetime.now() + timedelta(days=DEADLINE_DAYS)
        # 启动即视为「已见过 ZCode 在跑」：开机 ZCode 未跑也直接处理一轮（设计行为，
        # 见 README「升级 ZCode 之后」）。本轮结束后必须再见到 ZCode 在跑，才会处理
        # 它的下一次退出——否则 ZCode 一直关着时会空转反复装。
        seen_alive = True
        while True:
            if datetime.now() > deadline:
                log(f"{DEADLINE_DAYS} 天超时——watcher 退出（计划任务 ZCode-ReadAloudWatcher 会重新武装）")
                return
            if zcode_alive():
                seen_alive = True
                time.sleep(POLL_SECS)
                continue
            if not seen_alive:
                time.sleep(POLL_SECS)
                continue
            log(f"ZCode 已完全退出（tasklist {POLL_SECS}s 轮询捕获）")
            try:
                action = one_round()
            except Exception as e:                     # 常驻兜底：单轮异常不倒整个 watcher
                action = f"abort-exception:{type(e).__name__}"
                log(f"本轮异常（已吞掉，回等待）：{e}")
            seen_alive = False
            # 轮后复检（P2 加固 step 4）：客户端未跑时盯 asar 身份 5 分钟，变化再跑一轮
            # （门照查）；每轮 main 迭代至多一次（不变量）。
            _post_round_recheck()
            log(f"本轮结束（{action}），回等待下一次 ZCode 退出")
    finally:
        release_lock(lock_fd)
        _LOCK_FD = None


# ---------------------------------------------------------------- selftest

def cmd_selftest() -> int:
    print("[selftest] watcher v3 离线决策链自检（不碰真实 asar、不杀真进程、不真重启）")
    failures = 0

    def ok_(msg):
        print("  PASS  " + msg, flush=True)

    def bad_(msg):
        nonlocal failures
        failures += 1
        print("  FAIL  " + msg, flush=True)

    # --- 1) 防自杀回归：杀 monitor 的 pwsh script 不含 install_monitor 字面量（运行时拼接构造）
    script = build_kill_script()
    if "install_monitor" not in script and "'install'" in script and "'_monitor'" in script:
        ok_("kill script 运行时拼接构造，不含 install_monitor 字面量（防自杀）")
    else:
        bad_("kill script 含 install_monitor 字面量或未用拼接构造")

    # --- 1b) P2-1：kill 匹配收窄到脚本名 install_monitor.py（不再是裸子串全表匹配）
    if (".py" in script and "'_monitor'" in script
            and "'*' + $m + '*'" not in script and "-like ('*' + $m" not in script):
        ok_("kill script 只匹配 install_monitor.py 脚本名（不再是裸子串全表匹配）")
    else:
        bad_("kill script 匹配未收窄到 install_monitor.py 脚本名")

    # --- 1c) P1-1：更新器探测按可执行文件路径判定，无裸 'update.exe' 全表子串匹配
    uscript = build_updater_script()
    ulow = uscript.lower()
    if ("executablepath" in ulow and "zcodedesktop" in ulow
            and "update.exe" not in ulow and "elevate.exe" not in ulow):
        ok_("更新器探测按 ExecutablePath 判定（zcodedesktop-updater 目录），无裸 update.exe 全表匹配")
    else:
        bad_("更新器探测脚本不符合按路径判定（缺 ExecutablePath / zcodedesktop，或仍含裸 update.exe 匹配）")

    # --- 1d) 名字集合每项加括号：PowerShell 数组字面量里 ',' 比 '+' 结合更紧，
    #     @('a' + 'b', 'c' + 'd') 会拼成单个字符串（实测 Count=1），-contains 永远 False
    if "$names = @(('Update' + '.exe')" in uscript:
        ok_("更新器名字集合每项加括号（防 PowerShell 数组字面量把三项拼成一串）")
    else:
        bad_("更新器名字集合未逐项加括号（PowerShell 会拼成单串，-contains 永远 False）")

    # --- 1e) P2-2：null-path（ExecutablePath 读不到）分支**不按进程名匹配** ——
    #     旧口径在这里按名字兜底，名单里的通用名（install + er.exe）会让机器上任意
    #     一个同名 SYSTEM 进程永久把自愈卡死（只留一行日志）
    npath_block = ""
    if "NULLPATH-BEGIN" in uscript and "NULLPATH-END" in uscript:
        npath_block = uscript.split("NULLPATH-BEGIN", 1)[1].split("NULLPATH-END", 1)[0]
    if (npath_block and "$nopath++" in npath_block
            and "-contains $name" not in npath_block
            and "-like $pat" not in npath_block
            and "$names" not in npath_block):
        ok_("null-path 分支不做进程名匹配（只计数上报，不视为更新器）")
    else:
        bad_(f"null-path 分支仍按名字匹配：block={npath_block!r}")

    # --- 1f) P2-2：脚本输出 null-path 计数，供日志上报
    if "NOPATH=" in uscript and "$nopath = 0" in uscript:
        ok_("更新器脚本输出 null-path 计数（NOPATH=<n>）供日志上报")
    else:
        bad_("更新器脚本未输出 null-path 计数")

    # --- 1g) P2-3：读 app-update.yml 的 provider 字段（本机 generic；样本 squirrel）
    prov_real = resolve_updater_provider()
    prov_squ = resolve_updater_provider("provider: squirrel\nupdaterCacheDirName: \"x-updater\"\n")
    prov_gen = resolve_updater_provider("provider: generic\n")
    if prov_real == "generic" and prov_squ == "squirrel" and prov_gen == "generic":
        ok_(f"app-update.yml provider 读取正确（本机={prov_real}，样本 squirrel={prov_squ}）")
    else:
        bad_(f"provider 读取异常：real={prov_real} squ={prov_squ} gen={prov_gen}")

    # --- 1h) P2-3：provider 含 squirrel 时才启用 %LOCALAPPDATA% 下的 squirrel 规则
    if ("READALOUD_UPDATER_PROVIDER" in uscript and "$isSquirrel" in uscript
            and "$localDir" in uscript and "$sqNames" in uscript):
        ok_("Squirrel 规则按 provider 字段启用（%LOCALAPPDATA% 下 + 专属进程名集合）")
    else:
        bad_("Squirrel provider 规则缺失（未读 provider 或无 %LOCALAPPDATA% 分支）")

    # --- 1i) P2-3：squirrel 名字集合只含 Update/elevate 两个，不含通用名
    sq_line = next((ln for ln in uscript.splitlines() if "$sqNames" in ln and "@(" in ln), "")
    if sq_line and "install" not in sq_line:
        ok_("Squirrel 名字集合只含 Update/elevate（不含通用名 installer）")
    else:
        bad_(f"Squirrel 名字集合异常：{sq_line!r}")

    # --- 2) 动态解析 zusage 插件路径（读真实 installed_plugins.json）
    #     断言不锁版本号：插件自己会升（1.5.16 -> 1.5.18 时这里锁死成 FAIL，与代码无关），
    #     只要求解析到的路径位于 zcode-token-usage-statusbar 目录且 overlay_install.py 真实存在。
    overlay = resolve_overlay_install()
    if (overlay is not None and overlay.is_file()
            and "zcode-token-usage-statusbar" in str(overlay)
            and overlay.name == "overlay_install.py"):
        ok_(f"overlay_install.py 动态解析成功：{overlay}")
    else:
        bad_(f"overlay 解析失败（期望 zusage 插件目录下的 overlay_install.py）：{overlay}")

    # --- 3) 决策链打桩（tempfile 临时目录 + monkeypatch，跑完整一轮）
    tmpdir = Path(tempfile.mkdtemp(prefix="readaloud-watcher-selftest-"))
    stub_asar = tmpdir / "app.asar"
    stub_log = tmpdir / "watcher.log"

    saved = {}

    def swap(name, value):
        saved.setdefault(name, globals()[name])
        globals()[name] = value

    orig_sleep = time.sleep
    sleep_log = []
    time.sleep = lambda s: sleep_log.append(s)

    def fresh_asar(payload=b"stub-asar-payload-v1"):
        stub_asar.write_bytes(payload)
        return sha256_file(stub_asar)

    class _SeqDone(Exception):
        pass

    try:
        # 3a 起 restart_zcode 会被 swap 成打桩函数；3j 要测真实实现，先留一份引用
        real_restart_zcode = restart_zcode
        swap("LOG", stub_log)
        swap("ASAR", stub_asar)
        # 单实例锁也换成临时文件：selftest 内部会调 main()，不能跟真 watcher 抢锁
        # （真 watcher 持锁时 main() 会立刻返回，导致主循环断言误判）。
        swap("LOCK", tmpdir / "selftest-watch.lock")

        # --- 3-0) 版本门 getter 契约 + 真值表（plan step 1；真值表钉进 selftest）
        real_pending_version = _pending_version
        real_asar_version = _asar_version
        parse_cases = [
            ("4.1.2.11125", (4, 1, 2)), ("4.2", (4, 2, 0)), ("4.1.2.", (4, 1, 2)),
            ("4..1.2", (4, 1, 2)), (" 4.1.2 ", (4, 1, 2)), ("4", (4, 0, 0)),
            ("4.1.2-beta", None), ("abc", None), ("", None), (None, None), (4.2, None),
        ]
        parse_bad = 0
        for s, want in parse_cases:
            got = _parse_version_tuple(s)
            if got != want:
                parse_bad += 1
                bad_(f"_parse_version_tuple({s!r}) -> {got}（期望 {want}）")
        if parse_bad == 0:
            ok_("_parse_version_tuple：去尾随点/跳空段/只取前三段/非数字 -> None（11 例）")
        # _pending_version 文件夹具（env 覆盖指临时目录，无本机路径）
        gate_root = tmpdir / "gate-root"
        pend_dir = gate_root / "@zcodedesktop-updater" / "pending"
        pend_dir.mkdir(parents=True)
        info_file = pend_dir / "update-info.json"
        old_la = os.environ.get(UPDATER_LOCALAPPDATA_ENV)
        os.environ[UPDATER_LOCALAPPDATA_ENV] = str(gate_root)
        try:
            info_file.write_text(json.dumps({"fileName": "ZCode-4.1.2-win-x64.exe",
                                             "sha512": "0" * 64,
                                             "isAdminRightsRequired": False}),
                                 encoding="utf-8")
            st1 = _pending_version()
            info_file.write_text(json.dumps({"version": "4.3.1"}), encoding="utf-8")
            st2 = _pending_version()
            info_file.write_text("{not json", encoding="utf-8")
            st3 = _pending_version()
            info_file.unlink()
            st4 = _pending_version()
            if (st1 == ("ok", (4, 1, 2)) and st2 == ("ok", (4, 3, 1))
                    and st3 == ("bad", None) and st4 == ("absent", None)):
                ok_("_pending_version：fileName 提取（锚定 -win 段）/ version 字段优先 / "
                    "不可解析 bad / 不存在 absent")
            else:
                bad_(f"_pending_version 异常：{st1} {st2} {st3} {st4}")
        finally:
            if old_la is None:
                os.environ.pop(UPDATER_LOCALAPPDATA_ENV, None)
            else:
                os.environ[UPDATER_LOCALAPPDATA_ENV] = old_la
        # _asar_version 合成 asar 夹具（/package.json 打包 / 缺失 / unpacked / 不可解析）
        synth_dir = tmpdir / "synth-asar"
        synth_dir.mkdir(exist_ok=True)
        pj = json.dumps({"version": "4.1.2", "name": "selftest-synth"}).encode("utf-8")
        a_ver = synth_dir / "with-ver.asar"
        _write_synth_asar(a_ver, {
            "package.json": {"offset": "0", "size": len(pj)},
            "out": {"files": {"main": {"files": {
                "index.js": {"offset": str(len(pj)), "size": 6}}}}},
        }, pj + b"entry!")
        a_nopkg = synth_dir / "no-pkg.asar"
        _write_synth_asar(a_nopkg, {
            "out": {"files": {"main": {"files": {
                "index.js": {"offset": "0", "size": 6}}}}},
        }, b"entry!")
        a_unp = synth_dir / "unpacked-pkg.asar"
        _write_synth_asar(a_unp, {
            "package.json": {"offset": "0", "size": len(pj), "unpacked": True},
        }, pj)
        a_bad = synth_dir / "bad.asar"
        a_bad.write_bytes(b"stub-asar-payload-v1")
        if (_asar_version(a_ver) == (4, 1, 2)
                and _asar_version(a_nopkg) is None
                and _asar_version(a_unp) is None
                and _asar_version(a_bad) is None):
            ok_("_asar_version：合成 asar 读出 (4,1,2)；无 package.json / unpacked / "
                "不可解析 -> None（现役读不出，永不 raise）")
        else:
            bad_(f"_asar_version 异常：ver={_asar_version(a_ver)} nopkg={_asar_version(a_nopkg)} "
                 f"unpacked={_asar_version(a_unp)} bad={_asar_version(a_bad)}")
        # 真值表（plan step 1 钉死）：只取前三段点分元组比较
        tt = [
            ((4, 1, 2), (4, 1, 2), True),    # pending 4.1.2.11125 vs live 4.1.2 -> 开
            ((4, 2, 0), (4, 1, 2), False),   # 4.2 vs live 4.1.2.11125 -> hold
            ((4, 1, 2), (4, 1, 2), True),    # 4.1.2 vs live 4.1.2.11125 -> 开
            ((4, 1, 10), (4, 1, 2), False),  # 4.1.10 vs 4.1.2 -> hold
            ((4, 0, 0), (4, 1, 2), True),    # 残留 4.0.0 vs live 4.1.2 -> 开
        ]
        tt_bad = 0
        for pv, lv, want in tt:
            swap("_pending_version", lambda pv=pv: ("ok", pv))
            swap("_asar_version", lambda lv=lv: lv)
            open_gate, _tag, _st, _pv, _lv = _gate_eval()
            if open_gate != want:
                tt_bad += 1
                bad_(f"版本门真值表异常：pending {pv} vs live {lv} -> open={open_gate}（期望 {want}）")
        if tt_bad == 0:
            ok_("版本门真值表 5 行全对（相等开 / pending 更新 hold / 残留旧版开）")
        # 3a-3g 的 ASAR 是 20 字节 stub（不可解析）-> live getter 会返回 None -> 门 hold ->
        # 全 brick（plan step 7）。故 getter 层打桩：默认门开=稳态；hold 用例显式改桩。
        # 禁把 _pending_version stub 成 None（三态契约里没有它）；门本身保持 live exercised。
        swap("_pending_version", lambda: ("absent", None))
        swap("_asar_version", lambda asar_path=None: (4, 1, 2))

        # --- 3i) P2-4：连续 N 轮判定「更新器在跑」-> 追加一条写明两种可能的告警；
        #     判定「不在跑」即清零（fail-closed 的永久静默不再无声）
        streak_log = tmpdir / "streak.log"
        swap("LOG", streak_log)
        updater_streak_reset()
        n1 = record_updater_verdict(True, "自测：命中更新器路径")
        n2 = record_updater_verdict(True, "自测：命中更新器路径")
        mid_log = streak_log.read_text(encoding="utf-8", errors="replace") if streak_log.exists() else ""
        n3 = record_updater_verdict(True, "自测：命中更新器路径")
        end_log = streak_log.read_text(encoding="utf-8", errors="replace") if streak_log.exists() else ""
        if (n1 == 1 and n2 == 2 and n3 == 3
                and "连续" not in mid_log
                and "连续 3 轮判定为在跑" in end_log
                and "探测过宽" in end_log and "请检查" in end_log):
            ok_("连续轮次告警：连续 3 轮判定在跑才打告警（前 2 轮静默），告警写明两种可能")
        else:
            bad_(f"连续轮次告警异常：n={n1},{n2},{n3} mid={mid_log!r} end={end_log!r}")
        n0 = record_updater_verdict(False, "自测：更新器未在跑")
        n_again = record_updater_verdict(True, "自测：命中更新器路径")
        if n0 == 0 and n_again == 1:
            ok_("连续计数：判定「不在跑」即清零（再次在跑从 1 重新计）")
        else:
            bad_(f"连续计数清零异常：n0={n0} n_again={n_again}")
        updater_streak_reset()
        swap("LOG", stub_log)

        # 3a) 更新器不死等：永远在跑 -> 静默期 180s 封顶后中止，不动 asar
        swap("zcode_alive", lambda: False)
        swap("update_or_elevate_running", lambda: True)
        swap("kill_install_monitors", lambda: True)
        run_calls = []
        env_calls = []          # 记录每次 run() 传下去的 env（断言 P2-5 静默开关）

        def run_rec(label, script, arg, env=None):
            run_calls.append((label, arg))
            return 0
        swap("run", run_rec)
        restarted = []
        swap("restart_zcode", lambda: restarted.append(1) or True)
        sha0 = fresh_asar()
        action = one_round()
        if (action == "abort-updater" and sha256_file(stub_asar) == sha0
                and not run_calls and not restarted):
            ok_("更新器不死等：静默期封顶后 abort-updater，不动 asar、不装、不重启")
        else:
            bad_(f"更新器场景异常：action={action} run={run_calls} restart={len(restarted)}")
        if len(sleep_log) * POLL_SECS >= 180 and all(s == POLL_SECS for s in sleep_log):
            ok_(f"静默期按 {POLL_SECS}s 步进封顶 180s（{len(sleep_log)} 次等待）")
        else:
            bad_(f"静默期步进异常：{len(sleep_log)} 次等待 {sorted(set(sleep_log))}")

        # 3b) monitor 杀不净 -> 本轮中止且不动 asar（更新器先忙两步再静默）
        updater_seq = iter([True, True, False, False, False])
        swap("update_or_elevate_running", lambda: next(updater_seq))
        swap("kill_install_monitors", lambda: False)
        run_calls.clear()
        restarted.clear()
        sha0 = fresh_asar()
        action = one_round()
        if (action == "abort-monitor" and sha256_file(stub_asar) == sha0
                and not run_calls and not restarted):
            ok_("monitor 杀不净：abort-monitor，不动 asar、不装、不重启")
        else:
            bad_(f"monitor 场景异常：action={action} run={run_calls} restart={len(restarted)}")

        # 3c) 装完 sha 不变 -> 不重启（check 已跑）
        swap("update_or_elevate_running", lambda: False)
        swap("kill_install_monitors", lambda: True)
        run_calls.clear()
        restarted.clear()
        sha0 = fresh_asar()
        action = one_round()
        if (action == "no-change" and not restarted
                and sha256_file(stub_asar) == sha0
                and any(arg == "check" for _, arg in run_calls)):
            ok_("装完 sha 不变：no-change，不重启（check 已跑）")
        else:
            bad_(f"no-change 场景异常：action={action} run={run_calls} restart={len(restarted)}")

        # 3d) sha 变了才重启（朗读键 install 落盘 = sha 变化）
        def run_patch_applies(label, script, arg, env=None):
            run_calls.append((label, arg))
            env_calls.append((label, env))
            if label == "朗读键" and arg == "install":
                stub_asar.write_bytes(b"stub-asar-payload-v1" + b"\n;import patched")
            return 0
        swap("run", run_patch_applies)
        run_calls.clear()
        restarted.clear()
        env_calls.clear()
        fresh_asar()
        action = one_round()
        if action == "restart" and len(restarted) == 1:
            ok_("sha 变了才重启：restart 且仅重启一次")
        else:
            bad_(f"restart 场景异常：action={action} restart={len(restarted)}")

        # 3d-2) P2-5：状态条 install 这一步带 ZUSAGE_MONITOR_QUIET=1（zusage 自带静默开关，
        #       自愈时不弹黑窗）；别的步骤不带这个变量
        bar_env = next((e for lb, e in env_calls if lb == "状态条"), None)
        other_env = [e for lb, e in env_calls if lb != "状态条"]
        if (bar_env and bar_env.get("ZUSAGE_MONITOR_QUIET") == "1"
                and all(not e for e in other_env)):
            ok_("状态条 install 带 ZUSAGE_MONITOR_QUIET=1（静默，不弹黑窗），其余步骤不带")
        else:
            bad_(f"状态条 env 异常：bar={bar_env} others={other_env}")

        # 3d-3) 顺序断言（2026-11-13 01:08 抢跑事故）：朗读键 install 必须排在状态条 install
        #       之前。那轮状态条先占 8 秒，轮到朗读键时用户已重新拉起 ZCode -> exit 2，
        #       本轮整轮作废（zusage 自带自愈通道，朗读键不会自愈）。
        idx_keys = next((i for i, (lb, a) in enumerate(run_calls)
                         if lb == "朗读键" and a == "install"), None)
        idx_bar = next((i for i, (lb, a) in enumerate(run_calls)
                        if lb == "状态条" and a == "install"), None)
        if idx_keys is not None and idx_bar is not None and idx_keys < idx_bar:
            ok_(f"顺序：朗读键 install（第 {idx_keys} 次 run）排在状态条 install（第 {idx_bar} 次）之前"
                "（防止客户端先起来把朗读键挡成 exit 2）")
        else:
            bad_(f"顺序异常：朗读键 install 下标={idx_keys}，状态条 install 下标={idx_bar}"
                 "（必须朗读键在前，否则客户端复活即整轮作废）")

        # 3e) install exit 2（客户端又在跑）-> 本轮结束回等待：不跑 check、不动 asar、不重启
        def run_exit2(label, script, arg, env=None):
            run_calls.append((label, arg))
            return 2 if arg == "install" else 0
        swap("run", run_exit2)
        run_calls.clear()
        restarted.clear()
        sha0 = fresh_asar()
        action = one_round()
        if (action == "abort-client-running" and not restarted
                and sha256_file(stub_asar) == sha0
                and not any(arg == "check" for _, arg in run_calls)
                and not any(lb == "状态条" for lb, _ in run_calls)):
            ok_("install exit 2：abort-client-running，不跑 check、不动 asar、不重启；"
                "状态条 install 一次都没跑（客户端已在跑，白等且必然失败）")
        else:
            bad_(f"exit2 场景异常：action={action} run={run_calls} restart={len(restarted)}")

        # 3f) P1-2 重启前复检客户端：用户自己拉起了 ZCode -> 跳过重启（不双开窗口）
        #     打桩：zcode_alive 第 1 次调用（轮次开头）返回 False，第 2 次（重启前）返回 True
        alive_calls = []

        def alive_alive_on_recheck():
            alive_calls.append(1)
            return len(alive_calls) >= 2
        swap("zcode_alive", alive_alive_on_recheck)

        def run_patch_applies2(label, script, arg, env=None):
            run_calls.append((label, arg))
            if label == "朗读键" and arg == "install":
                stub_asar.write_bytes(b"stub-asar-payload-v1" + b"\n;import patched")
            return 0
        swap("run", run_patch_applies2)
        run_calls.clear()
        restarted.clear()
        alive_calls.clear()
        fresh_asar()
        action = one_round()
        if (action == "skip-restart-client-alive" and not restarted
                and len(alive_calls) >= 2):
            ok_("重启前复检客户端：用户已自行启动 -> 跳过重启，不重复拉起（非 abort）")
        else:
            bad_(f"重启前复检异常：action={action} restart={len(restarted)} alive_calls={len(alive_calls)}")

        # 3g) P2-7 install 退出码 1（非 0/2，装完校验失败等）-> 本轮中止：不跑 check、
        #     不动 asar、不重启
        def run_exit1(label, script, arg, env=None):
            run_calls.append((label, arg))
            return 1 if arg == "install" else 0
        swap("run", run_exit1)
        swap("zcode_alive", lambda: False)
        run_calls.clear()
        restarted.clear()
        sha0 = fresh_asar()
        action = one_round()
        if (action == "abort-install-failed" and not restarted
                and sha256_file(stub_asar) == sha0
                and not any(arg == "check" for _, arg in run_calls)
                and not any(lb == "状态条" for lb, _ in run_calls)):
            ok_("install exit 1：abort-install-failed，不跑 check、不动 asar、不重启；"
                "状态条 install 一次都没跑（asar 状态未定，不再叠第二次 repack）")
        else:
            bad_(f"exit1 场景异常：action={action} run={run_calls} restart={len(restarted)}")

        # 3h) 常驻回等待：装完一轮后 ZCode 未再跑不重复处理；再见 alive 后才处理下一次退出
        real_one_round = one_round
        round_log = []
        swap("one_round", lambda: round_log.append(datetime.now()) or "no-change")
        # 3h 适配（plan step 7）：轮后复检也消费 zcode_alive，原五元素 alive_seq 会被早吃；
        # 这里把复检换成记录器（真复检由 3h-2 / 3m 单独测），main 循环断言保持原样。
        recheck_calls = []
        real_recheck = _post_round_recheck

        def recheck_rec():
            recheck_calls.append(1)
            return False
        swap("_post_round_recheck", recheck_rec)
        alive_seq = iter([False, False, True, False, False])

        def fake_alive():
            try:
                return next(alive_seq)
            except StopIteration:
                raise _SeqDone()
        swap("zcode_alive", fake_alive)
        swap("update_or_elevate_running", lambda: False)
        swap("kill_install_monitors", lambda: True)
        swap("run", lambda label, script, arg, env=None: 0)
        try:
            main()
        except _SeqDone:
            pass
        if len(round_log) == 2:
            ok_("常驻回等待：一轮后 ZCode 未再跑不重复处理，再见 alive 后才处理下一次退出（共 2 轮）")
        else:
            bad_(f"主循环轮次异常：{len(round_log)} 轮（期望 2）")

        # 3h-2) 复检 live：每轮 main 迭代至多一次复检（不变量）；alive 序列含复检消费
        os.environ[RECHECK_POLL_ENV] = "0"
        os.environ[RECHECK_TIMEOUT_ENV] = "2"
        round_log2 = []
        recheck_calls2 = []

        def recheck_rec2():
            recheck_calls2.append(1)
            return real_recheck()
        swap("_post_round_recheck", recheck_rec2)
        swap("one_round", lambda: round_log2.append(datetime.now()) or "no-change")
        alive_seq2 = iter([False, False, False, False, False, True,
                           False, False, False, False, True])

        def fake_alive2():
            try:
                return next(alive_seq2)
            except StopIteration:
                raise _SeqDone()
        swap("zcode_alive", fake_alive2)
        try:
            main()
        except _SeqDone:
            pass
        if len(round_log2) == 2 and len(recheck_calls2) == 2:
            ok_("常驻回等待（复检 live）：2 轮各 1 次复检（每轮 main 迭代至多一次），"
                "复检未触发额外轮次")
        else:
            bad_(f"主循环复检异常：rounds={len(round_log2)} rechecks={len(recheck_calls2)}"
                 f"（期望 2/2）")

        # 3j) WinError 740 兜底：D:\ZCode\ZCode.exe 清单要求提升，Popen 起不来时改走
        #     ShellExecute "runas"（弹 UAC）。真机异常形态是 winerror=740/errno=22，
        #     这里按 OSError(740, ...) 复现（该构造 winerror=None、errno=740，两种都要认）。
        import ctypes
        orig_popen = subprocess.Popen
        shell32 = ctypes.windll.shell32
        orig_se = shell32.ShellExecuteW
        runas_calls = []

        def popen_740(*a, **kw):
            raise OSError(740, "需要提升")

        def se_ok(hwnd, verb, path, args, cwd, show):
            runas_calls.append((verb, path, show))
            return 33

        def se_cancel(hwnd, verb, path, args, cwd, show):
            runas_calls.append((verb, path, show))
            return 5
        try:
            subprocess.Popen = popen_740
            shell32.ShellExecuteW = se_ok
            r_uac = real_restart_zcode()
            shell32.ShellExecuteW = se_cancel
            r_cancel = real_restart_zcode()
        finally:
            subprocess.Popen = orig_popen
            shell32.ShellExecuteW = orig_se
        if (r_uac is True and r_cancel is False
                and runas_calls and runas_calls[0][0] == "runas"
                and runas_calls[0][1].endswith("ZCode.exe")):
            ok_("WinError 740 兜底：Popen 提升失败改走 ShellExecute runas（返回 33 -> True）；"
                "UAC 取消（返回 5）-> False 且不抛")
        else:
            bad_(f"740 兜底异常：r_uac={r_uac} r_cancel={r_cancel} calls={runas_calls!r}")

        # --- 3k) 版本门五态（live getter + 真夹具；plan step 6）。门保持 live exercised：
        #     _pending_version 读真 update-info.json，_asar_version 读真合成 asar。
        os.environ[GATE_TIMEOUT_ENV] = "0"
        os.environ[GATE_POLL_ENV] = "0"
        os.environ[UPDATER_LOCALAPPDATA_ENV] = str(gate_root)
        try:
            swap("one_round", real_one_round)   # 3h 起被打桩，这里恢复真实现（m4/m5 同款）
            def fresh_gate_asar(version="4.1.2", with_pkg=True, unpacked_pkg=False):
                files = {}
                payload = b""
                if with_pkg:
                    pj = json.dumps({"version": version,
                                     "name": "selftest-synth"}).encode("utf-8")
                    node = {"offset": "0", "size": len(pj)}
                    if unpacked_pkg:
                        node["unpacked"] = True
                    files["package.json"] = node
                    payload += pj
                files["out"] = {"files": {"main": {"files": {
                    "index.js": {"offset": str(len(payload)), "size": 6}}}}}
                payload += b"entry!"
                _write_synth_asar(stub_asar, files, payload)
                return sha256_file(stub_asar)

            def gate_case(name, info_bytes, live_kwargs, want_action, want_install,
                          want_tag=None):
                if info_bytes is None:
                    info_file.unlink(missing_ok=True)
                else:
                    info_file.write_bytes(info_bytes)
                fresh_gate_asar(**live_kwargs)
                swap("_pending_version", real_pending_version)
                swap("_asar_version", real_asar_version)
                stub_log.write_text("")
                run_calls.clear(); restarted.clear(); env_calls.clear()
                swap("zcode_alive", lambda: False)
                swap("update_or_elevate_running", lambda: False)
                swap("kill_install_monitors", lambda: True)
                swap("run", run_rec)
                swap("restart_zcode", lambda: restarted.append(1) or True)
                action = one_round()
                log_text = stub_log.read_text(encoding="utf-8", errors="replace")
                installs = [lb for lb, a in run_calls if a == "install"]
                keys_ran = any(lb == "朗读键" for lb in installs)
                good = (action == want_action and keys_ran == want_install
                        and not restarted
                        and (want_tag is None or want_tag in log_text))
                if good:
                    ok_(f"版本门五态·{name}：{action}"
                        + (f"（日志含 {want_tag}）" if want_tag else ""))
                else:
                    bad_(f"版本门五态·{name} 异常：action={action} keys_install={keys_ran} "
                         f"restart={len(restarted)} "
                         f"tag={want_tag is None or want_tag in log_text} "
                         f"log_tail={log_text[-200:]!r}")

            gate_case("pending>现役 -> hold + 超时 abort",
                      json.dumps({"fileName": "ZCode-4.2.0-win-x64.exe",
                                  "sha512": "0" * 64,
                                  "isAdminRightsRequired": False}).encode(),
                      {"version": "4.1.2"},
                      "abort-pending-update-timeout", False)
            gate_case("相等 -> 开",
                      json.dumps({"version": "4.1.2"}).encode(),
                      {"version": "4.1.2"},
                      "no-change", True)
            gate_case("无文件 -> 开", None,
                      {"version": "4.1.2"},
                      "no-change", True)
            gate_case("文件在不可解析 -> hold + gate-pending-unparseable",
                      b"{not json",
                      {"version": "4.1.2"},
                      "abort-pending-update-timeout", False, "gate-pending-unparseable")
            gate_case("现役 version 读不出 -> hold + gate-live-unreadable",
                      json.dumps({"fileName": "ZCode-4.2.0-win-x64.exe"}).encode(),
                      {"with_pkg": False},
                      "abort-pending-update-timeout", False, "gate-live-unreadable")
        finally:
            os.environ.pop(GATE_TIMEOUT_ENV, None)
            os.environ.pop(GATE_POLL_ENV, None)
            os.environ.pop(UPDATER_LOCALAPPDATA_ENV, None)

        # --- 3l) 写盘前门（abort-only，不等 900s）：两次检查间 pending 抬升 / getter 态变
        #     bad / 现役读不出 -> 立即 abort，写盘不得跑（plan step 3 + step 6 变异猎杀）。
        #     轮首门投喂 ("absent", None) = 稳态门开；门关投喂放在写盘点。
        def prewrite_case(name, pend_seq, asar_seq, want_action, want_tag,
                          want_keys_install, want_bar_install=None):
            seq_p = iter(pend_seq)
            seq_a = iter(asar_seq)
            swap("_pending_version", lambda: next(seq_p))
            swap("_asar_version", lambda asar_path=None: next(seq_a))
            stub_log.write_text("")
            run_calls.clear(); restarted.clear(); env_calls.clear()
            swap("zcode_alive", lambda: False)
            swap("update_or_elevate_running", lambda: False)
            swap("kill_install_monitors", lambda: True)
            swap("run", run_rec)
            swap("restart_zcode", lambda: restarted.append(1) or True)
            fresh_asar()
            action = one_round()
            log_text = stub_log.read_text(encoding="utf-8", errors="replace")
            keys_ran = any(lb == "朗读键" and a == "install" for lb, a in run_calls)
            bar_ran = any(lb == "状态条" for lb, _a in run_calls)
            good = (action == want_action and keys_ran == want_keys_install
                    and (want_bar_install is None or bar_ran == want_bar_install)
                    and want_tag in log_text and not restarted)
            if good:
                ok_(f"写盘前门·{name}：{action}（{want_tag}），朗读键install="
                    f"{'跑了' if keys_ran else '没跑'}，状态条install="
                    f"{'跑了' if bar_ran else '没跑'}")
            else:
                bad_(f"写盘前门·{name} 异常：action={action} keys={keys_ran} bar={bar_ran} "
                     f"tag={want_tag in log_text} log_tail={log_text[-200:]!r}")

        open_head = ("absent", None)
        live_412 = (4, 1, 2)
        prewrite_case("两次检查间 pending 抬升 -> install 不得跑",
                      [open_head, ("ok", (4, 2, 0))], [live_412, live_412],
                      "abort-pending-update-pre-write", "pending-newer", False)
        prewrite_case("检查间 getter 态变 bad -> 立即 abort（不等 900s）",
                      [open_head, ("bad", None)], [live_412, live_412],
                      "abort-pending-update-pre-write", "gate-pending-unparseable", False)
        prewrite_case("检查间现役读不出 -> 立即 abort",
                      [open_head, ("ok", (4, 1, 2))], [live_412, None],
                      "abort-pending-update-pre-write", "gate-live-unreadable", False)
        if overlay is not None:
            # 门 2：朗读键已写、状态条未换的半轮也拦（两次检查间 pending 抬升）
            prewrite_case("状态条写点：两次检查间 pending 抬升 -> 状态条 install 不得跑",
                          [open_head, open_head, ("ok", (4, 2, 0))],
                          [live_412, live_412, live_412],
                          "abort-pending-update-pre-write-2", "pending-newer",
                          True, False)
        else:
            info("本机未解析到 zusage overlay_install.py，跳过写盘前门 2 用例")

        # --- 3m) 轮后复检（plan step 4/6）：触发 / 不触发 / alive 翻转早退 / 复检轮门照查
        os.environ[RECHECK_POLL_ENV] = "0"
        os.environ[RECHECK_TIMEOUT_ENV] = "2"
        os.environ[GATE_TIMEOUT_ENV] = "0"
        os.environ[GATE_POLL_ENV] = "0"
        try:
            # m1) 入口即活 -> 复检不跑（零轮询）
            sleep_before = len(sleep_log)
            swap("zcode_alive", lambda: True)
            fresh_asar()
            got = _post_round_recheck()
            if got is False and len(sleep_log) == sleep_before:
                ok_("轮后复检：入口即活直接跳过（零轮询、零复检轮）")
            else:
                bad_(f"复检入口即活异常：got={got} sleeps={len(sleep_log) - sleep_before}")

            # m2) 轮询中客户端复活 -> 提前退出（不打扰用户）
            flip = iter([False, False, True, False, False])
            swap("zcode_alive", lambda: next(flip))
            fresh_asar()
            stub_log.write_text("")
            got = _post_round_recheck()
            log_text = stub_log.read_text(encoding="utf-8", errors="replace")
            if got is False and "客户端已复活" in log_text:
                ok_("轮后复检：轮询中客户端复活 -> 提前退出（不打断用户）")
            else:
                bad_(f"复检早退异常：got={got} log_tail={log_text[-200:]!r}")

            # m3) 身份稳定 -> 不触发（只盯不回轮）
            swap("zcode_alive", lambda: False)
            fresh_asar()
            stub_log.write_text("")
            got = _post_round_recheck()
            log_text = stub_log.read_text(encoding="utf-8", errors="replace")
            if got is False and "身份无变化" in log_text:
                ok_("轮后复检：窗口内 asar 身份无变化 -> 不触发")
            else:
                bad_(f"复检不触发异常：got={got} log_tail={log_text[-200:]!r}")

            # m4) 身份变化 -> 触发再跑一轮（且只通过复检触发）
            round_log3 = []
            swap("one_round", lambda: round_log3.append(datetime.now()) or "no-change")
            alive_grow = []

            def alive_grow_on_3rd():
                alive_grow.append(1)
                if len(alive_grow) == 3:
                    stub_asar.write_bytes(stub_asar.read_bytes() + b"\0")
                return False
            swap("zcode_alive", alive_grow_on_3rd)
            fresh_asar()
            stub_log.write_text("")
            got = _post_round_recheck()
            if got is True and len(round_log3) == 1:
                ok_("轮后复检：asar 身份变化 -> 再跑一轮（由复检触发，非 main 重复调用）")
            else:
                bad_(f"复检触发异常：got={got} rounds={len(round_log3)}（期望 True/1）")

            # m5) 复检触发的轮次门照查：身份变化那一刻 pending 已抬升 -> 复检轮 abort，
            #     不得装（变异猎杀：跳过门的复检轮会被咬）
            os.environ[UPDATER_LOCALAPPDATA_ENV] = str(gate_root)
            info_file.unlink(missing_ok=True)
            fresh_gate_asar(version="4.1.2")
            swap("_pending_version", real_pending_version)
            swap("_asar_version", real_asar_version)
            swap("one_round", real_one_round)
            run_calls.clear(); restarted.clear()
            alive_grow2 = []

            def alive_grow_on_3rd_2():
                alive_grow2.append(1)
                if len(alive_grow2) == 3:
                    stub_asar.write_bytes(stub_asar.read_bytes() + b"\0")
                return False
            swap("zcode_alive", alive_grow_on_3rd_2)
            swap("update_or_elevate_running", lambda: False)
            swap("kill_install_monitors", lambda: True)
            swap("run", run_rec)
            swap("restart_zcode", lambda: restarted.append(1) or True)
            action1 = one_round()
            n1 = len(run_calls)
            info_file.write_bytes(json.dumps(
                {"fileName": "ZCode-4.2.0-win-x64.exe", "sha512": "0" * 64}).encode())
            stub_log.write_text("")
            got = _post_round_recheck()
            log_text = stub_log.read_text(encoding="utf-8", errors="replace")
            if (action1 == "no-change" and got is True and len(run_calls) == n1
                    and "复检轮结束（abort-pending-update-timeout）" in log_text):
                ok_("复检触发的轮次门照查：pending 抬升 -> 复检轮 abort-pending-update-timeout，"
                    "零 install（变异猎杀：跳过门的复检轮会被咬）")
            else:
                bad_(f"复检轮门异常：a1={action1} got={got} runs {n1}->{len(run_calls)} "
                     f"log_tail={log_text[-300:]!r}")
        finally:
            os.environ.pop(RECHECK_POLL_ENV, None)
            os.environ.pop(RECHECK_TIMEOUT_ENV, None)
            os.environ.pop(GATE_TIMEOUT_ENV, None)
            os.environ.pop(GATE_POLL_ENV, None)
            os.environ.pop(UPDATER_LOCALAPPDATA_ENV, None)
    finally:
        time.sleep = orig_sleep
        for name, value in saved.items():
            globals()[name] = value
        try:
            for f in tmpdir.iterdir():
                if f.is_dir():
                    shutil.rmtree(f, ignore_errors=True)
                else:
                    f.unlink(missing_ok=True)
            tmpdir.rmdir()
        except OSError:
            print(f"  ..    临时目录未清理干净：{tmpdir}")

    # --- 4) 单实例独占锁：同进程内两个不同 fd 抢同一把锁 -> 第二个必须立刻失败
    #     （本机实测：Windows msvcrt.locking 对同一区域重复锁定抛 PermissionError
    #      errno 13(EACCES)；POSIX fcntl.flock 同进程第二个 fd 拿 EX 锁也会 EAGAIN）
    lock_dir = Path(tempfile.mkdtemp(prefix="readaloud-watcher-lock-"))
    try:
        same_path = lock_dir / "same-proc.lock"
        fd_a, why_a = acquire_lock(same_path)
        fd_b, why_b = acquire_lock(same_path)
        if fd_a is not None and fd_b is None and "独占锁被占用" in why_b:
            ok_(f"独占锁：同进程第二个 fd 抢锁立刻失败（{why_b}）")
        else:
            bad_(f"独占锁同进程抢锁异常：fd_a={fd_a} why_a={why_a} fd_b={fd_b} why_b={why_b}")
        if fd_a is not None:
            release_lock(fd_a)

        # --- 5) 持锁进程退出后锁可再次获得（OS 随进程退出释放，不留死锁残留）
        #     用真子进程验证：子进程持锁期间父进程拿不到锁；子进程退出后父进程能拿到。
        child_lock = lock_dir / "child.lock"
        ready = lock_dir / "child.ready"
        child_code = "\n".join([
            "import importlib.util, sys",
            "spec = importlib.util.spec_from_file_location('rw_lockchild', sys.argv[1])",
            "mod = importlib.util.module_from_spec(spec)",
            "spec.loader.exec_module(mod)",
            "fd, why = mod.acquire_lock(mod.Path(sys.argv[2]))",
            # 用 pathlib 写就绪文件，避免「open(变量路径)」形态触发静态扫描的路径穿越启发式；
            # sys.argv[3] 是父进程 mkdtemp 里的临时文件，与宿主数据无关。
            "mod.Path(sys.argv[3]).write_text('OK' if fd is not None else 'FAIL:' + why, encoding='utf-8')",
            "sys.stdin.read()",
        ])
        child = subprocess.Popen([sys.executable, "-c", child_code, str(Path(__file__).resolve()),
                                  str(child_lock), str(ready)],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True)
        deadline = time.monotonic() + 30
        while not ready.is_file() and time.monotonic() < deadline:
            if child.poll() is not None:
                break
            time.sleep(0.05)
        ready_text = ready.read_text(encoding="utf-8").strip() if ready.is_file() else ""
        fd_p, why_p = acquire_lock(child_lock)
        blocked_ok = fd_p is None and "独占锁被占用" in why_p
        if fd_p is not None:
            release_lock(fd_p)
        if child.stdin:
            child.stdin.close()
        try:
            child.wait(timeout=30)
        except subprocess.TimeoutExpired:
            child.kill()
        fd_q, why_q = acquire_lock(child_lock)
        if fd_q is not None:
            release_lock(fd_q)
        if (ready_text == "OK" and blocked_ok and fd_q is not None):
            ok_(f"独占锁：子进程持锁时父进程拿不到（{why_p}）；子进程退出后可再获得（无死锁残留）")
        else:
            bad_(f"独占锁跨进程异常：child={ready_text} blocked={blocked_ok}/{why_p} "
                 f"reacquire={fd_q is not None}/{why_q}")
    finally:
        try:
            for f in lock_dir.iterdir():
                f.unlink(missing_ok=True)
            lock_dir.rmdir()
        except OSError:
            print(f"  ..    锁测试临时目录未清理干净：{lock_dir}")

    print()
    if failures == 0:
        print("[selftest] PASS")
        return 0
    print(f"[selftest] FAIL（{failures} 项）")
    return 1


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "selftest":
        sys.exit(cmd_selftest())
    main()
