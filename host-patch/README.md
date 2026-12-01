# host-patch — 把 🔊 朗读按钮插进 ZCode 消息操作栏

在 ZCode 每条**助手回复**的操作栏（复制 / 赞 / 踩 / 分叉 / 钩子 / 时间戳）里加一个朗读按钮，
点一下用 **edge-tts 神经音色**（默认 `zh-CN-XiaoxiaoNeural`）流式朗读这条回复，再点停止。

> 🔊 右边的倍速小按钮：点击循环 `1.0× → 1.25× → 1.5× → 2.0× → 0.75×`，选择写进
> `localStorage["readaloud.rate"]`，热重载 / 重启后自动恢复；倍速是**播放器变速**
> （`audio.playbackRate`）：播放中改倍速**立即生效**（0 延迟、进度连续、不发新的
> `/tts` 请求，preservePitch 默认保留音高），不再重合成；每个新创建的 audio 元素
> 初始也带当前倍速；服务端合成统一原速（`/tts` 固定 `rate=+0%`）；停止状态下只改
> 设置、不启动播放；降级 `speechSynthesis` 路径仍按新的 `u.rate` 出下一块。

> 这是「C 方案」：改宿主 `app.asar` 入口，追加一行 dynamic import。
> A/B 方案（CLI + 技能 + MCP 侧栏面板）在仓库上层，不依赖本目录。

---

## 文件

| 文件 | 作用 |
|---|---|
| `readaloud-loader.cjs` | **主进程**：解析 python → 起 127.0.0.1 临时端口 HTTP 桥（`/health` `/voices` `/tts` 流式）→ 只向 URL 含 `app.asar/out/renderer` 的窗口注入渲染脚本；失败只记日志 |
| `readaloud-renderer.js` | **渲染层**：定位操作栏 → clone 复制按钮 → 喇叭图标 + `aria-label="朗读"` → 🔊 后插倍速按钮（循环 `1.0×/1.25×/1.5×/2.0×/0.75×`，存 localStorage）→ 点击取活节点 `innerText` → 按句切块流式 `<audio>` 播放 → 再点停止 → 不可用时降级 `speechSynthesis` → `MutationObserver` 兜底重注入 |
| `patch-readaloud.py` | **asar 补丁器**：`selftest` / `install` / `remove` / `check` |
| `readaloud-keys-watcher.py` | **watcher v3（常驻）**：等 ZCode 完全退出 → **版本门**（pending 更新包版本 > 现役 `app.asar` 版本 = 换包未完成：5s 轮询等相等，900s 上限 fail-closed abort；`update-info.json` 不可解析 / 现役版本读不出同样 hold+告警） → 等自动更新器静默（按 `ExecutablePath` 判定；读不到路径的进程一律不判为更新器；Squirrel provider 另认 `%LOCALAPPDATA%` 布局） → 清残留 `install_monitor` → **写盘前版本门**（abort-only：朗读键 install 前、状态条 install 前各查一次，关了立即 abort，不等 900s） → 装朗读键（消息操作栏按钮） → 校验朗读键注入行（check） → 装 zusage 状态条补丁 → **仅 `app.asar` sha256 变化才重启**（重启前复检客户端，避免双开）；轮后复检（客户端未跑时盯 asar 身份 `(size, mtime_ns)` 5 分钟，变化再跑一轮，门照查）；`selftest` 子命令离线自检决策链；5s 轮询；7 天超时退出，由计划任务重新武装 |
| `arm-watcher.ps1` | 武装脚本（幂等）：`readaloud-keys-watcher.py` 已在跑则跳过，否则隐藏窗口启动它；python 解释器分级探测（默认安装位 → `Get-Command python/python3` → 报错退出非 0）；计划任务 `ZCode-ReadAloudWatcher`（登录时 + 每小时）的入口 |
| `register-task.ps1` | 计划任务注册脚本（幂等）：注册/更新 `ZCode-ReadAloudWatcher`（AtLogOn 当前用户 + 每小时重复；动作 = pwsh 全路径跑 `arm-watcher.ps1`；主体 = 当前用户 Interactive，不用 S4U/密码；`MultipleInstances=IgnoreNew`；`ExecutionTimeLimit=0` 是**防御性设置**——arm 脚本用 `Start-Process`（无 `-Wait`）启动 watcher 后立刻退出，任务本体从不拥有 watcher 进程，当前实现下 `PT1H` 与 `PT0S` 无实际差别；将来若 arm 改成前台跑 watcher，`PT1H` 才会砍掉常驻进程）。**任务丢了就重跑它** |
| `install.ps1` / `uninstall.ps1` | PS7 runbook（全路径 `C:\Program Files\PowerShell\7\pwsh.exe`，自动用 PS7 重跑自己） |
| `state/entry-pristine.json` | 安装前入口指纹（按 asar 路径记录；`remove` 时用来断言字节回到原样；可删） |

零 npm 依赖。主进程只用 node 内置模块；合成走 `python -m edge_tts`。

---

## 安装 / 卸载

```powershell
# 先完全退出 ZCode（含托盘/后台进程），然后：
& 'C:\Program Files\PowerShell\7\pwsh.exe' -NoProfile -ExecutionPolicy Bypass -File .\install.ps1

# 安装后重启 ZCode，每条助手回复操作栏右侧出现 🔊

# 卸载（只剥离注入行）
& 'C:\Program Files\PowerShell\7\pwsh.exe' -NoProfile -ExecutionPolicy Bypass -File .\uninstall.ps1
```

直接调补丁器（等价）：

```powershell
python patch-readaloud.py check              # 注入状态 + 行数 + 入口语法（Electron --check）
python patch-readaloud.py selftest           # 重打包自检（乱序 asar 走结构判据；不动现役 asar）
python patch-readaloud.py install            # ZCode 运行中会拒绝
python patch-readaloud.py remove             # strip-only
python patch-readaloud.py install --asar "D:\Other\resources\app.asar"
```

`check` 退出码：`0` = PASS，`1` = FAIL，`3` = **NOT-INSTALLED**（未注入，多半是官方升级整包替换了
`app.asar`）。`3` 只表示「功能不在」，不代表 asar 有损坏，也不阻断任何写入操作。

路径解析（非默认安装位置时用）：

- **asar**：`--asar` 显式指定优先，其次环境变量 `READALOUD_ASAR`，最后兜底本机默认
  `D:\ZCode\resources\app.asar`。
- **ZCode 可执行文件**（入口语法检查用）：环境变量 `ZCODE_EXE`（旧名 `READALOUD_ZCODE_EXE` 仍兼容）
  优先，其次从 asar 路径反推 `<root>\ZCode.exe`，最后才兜底本机默认 `D:\ZCode\ZCode.exe`。

前置：`python -m pip install edge-tts`（未安装时按钮仍会出现，但只能走系统 `speechSynthesis` 机械音）。

---

## 三条硬规则（别改）

### 1. 禁止任何 `.tmp` / pending 待替换路径

ZCode 的自动更新走 `resources/app-update.yml` 里的 generic feed。若安装时把包写成
「待下次启动替换」，某次自动更新之后再启动，**旧 asar 会覆盖新版本** —— 整份客户端降级。
所以本工具在检测到 `ZCode.exe` 进程时**直接拒绝**，提示先退出；不存在「稍后自动完成」的分支。

### 2. 禁止用 `app.asar.orig` / 旧备份覆盖回滚

`resources/app.asar.orig`（2026-09-25）与 `app.asar.bak-orig-preinjection-*` 都比现役 asar
旧一个月。用它们覆盖 = 把客户端降级回一个月前，且会抹掉 zusage 等其它注入。
回滚**只做 strip-only**：删掉自己的注入行，其余字节原样保留。

### 3. 幂等靠正则，不靠「是否在尾部」

zusage 会自动重装自己的注入行（`hooks.json` 的 SessionStart 在每个会话启动时检测未注入即修复），
会把我们的行挤到**非尾部**。
按「尾部是不是我的行」判断会重复追加；本工具用唯一 token `readaloud-loader.cjs` 的正则
`re.sub` 清理所有历史行再追加一条，装完断言**恰好 1 处**。

---

## 端口与 token 机制

- HTTP 桥 `server.listen(0, '127.0.0.1')` —— **临时端口**，每次启动随机，不写死 47821，不怕占用。
- **每次启动生成随机 token**（24 字节 → hex），注入渲染层时随配置下发；所有路由都必须带
  （`?t=<token>` 或 `Authorization: Bearer <token>`），否则 401。
- 每个请求校验 `Host == 127.0.0.1:<port>`，防 DNS rebinding。
- **不发 `Access-Control-Allow-Origin: *`**：媒体请求（`<audio src>`）本来就不参与 CORS；
  `/health` `/voices` 按需**反射具体 Origin**（`null` / `file://` / `127.0.0.1` / `zcode://`），
  鉴权靠 token 而不是 CORS。
- **注入门控**：只有 `webContents.getURL()` 含 `app.asar/out/renderer` 的 `window` 才会收到
  渲染脚本与 token（主窗口 URL 形如
  `file:///<ZCodeRoot>/resources/app.asar/out/renderer/index.html?...`；本机示例为
  `file:///D:/ZCode/resources/app.asar/out/renderer/index.html?...`）。宿主日后若用
  `BrowserWindow` 打开外部网页，那个页面拿不到 token / 桥端口。
- `/tts` 并发上限 4，单次正文上限 1200 字（渲染层按 900 字切块），客户端断开即杀子进程。
- 单块合成有 **25 秒看门狗**：python 子进程超时被 kill，尚未出音频时回 `504`
  （`{"error":"synthesis timeout"}`），已出音频则断流让渲染层报错降级。

## 隐私与联网（重要）

- **消息正文会进本机进程列表**：渲染层取到的正文经 HTTP 请求传参给
  `python -m edge_tts --text <正文>`，同机其它进程/用户在进程列表中能看到这段命令行文本
  （Windows 任务管理器默认不显示命令行，但 `wmic`/`Get-CimInstance Win32_Process` 可见）。
  这段暴露只限本机，无落盘、无日志；但下一节的「离开本机」仍然成立。
- **edge-tts 是微软在线服务**：文本会发往微软的语音合成服务器（`speech.platform.bing.com`
  等），**离开本机**。涉及敏感内容的回复请勿点朗读，或先断网。
- **断网/连不上微软**时神经音色不可用，自动降级为系统 `speechSynthesis` 机械音
  （Windows 自带的 Huihui / Kangkang / Yaoyao），这条路径完全本地。
- 本地桥只绑 `127.0.0.1`、每次启动随机 token、校验 `Host`，不接受局域网访问。

## 流式是怎么做的

`python -m edge_tts --text … --voice …` 默认把 mp3 写到 **stdout**（`--write-media` 才落文件）。
主进程把子进程 stdout **直接 pipe 进 HTTP 响应**，拿到第一块数据才写 `200` 头，
渲染层用 `<audio src="http://127.0.0.1:<port>/tts?t=…&text=…">` 边下边播。
长文按句切块（≤900 字）顺序播放，每块一个 `<audio>`。

## DOM 定位（为什么这么写）

```
[class*="assistant-turn"]
├── div.flex.flex-col.gap-5            ← 正文：[class*="assistant-row"] [data-conversation-selectable]
├── div（diff 卡片，可选）
└── div.flex.items-center.gap-1.group-hover/assistant…   ← 操作栏（6 个子节点）
      复制 / 赞 / 踩 / 分叉 / 钩子 / 时间戳
```

注意：有的回合（历史/加载中/并行任务）**没有直系操作栏**，整个消息包在
`div.flex.flex-col.gap-5[&>[data-zcode-chat-loading-slot]…]` 里，里面只有正文深处的
「复制」。这种回合宁可不注入，等操作栏真正出现后由 observer 补进去。

- 操作栏定位按可靠性排序，**绝不返回 `assistant-turn` 本身或包裹整条消息的列容器**：
  1. `button[aria-label="赞"]` 的 `parentElement`（宿主动作栏最稳的锚）
  2. 否则 `button[aria-label="踩"]` 的 `parentElement`
  3. 否则 `button[aria-label="复制"]` 的 `parentElement`，且该父节点至少 3 个直系 `button`
     （挡掉正文代码块/表格里的单复制按钮）
  4. 最后才回退到 class 匹配（直系子节点带 `group-hover/assistant` 且含 `button`）
- **插入守卫**：`ensureButton` / `ensureSpeedButton` 只在「容器有直系子节点
  `button[aria-label="赞"|"踩"|"复制"]`」时才插；否则直接放弃，绝不 `appendChild` 到包裹容器
  （列容器是 `flex-col`，追加进去会让 🔊 和倍速各占一行、整体错位）。
- **游离按钮清理**：`sync()` 每轮移除「父容器不是合格操作栏」的
  `button[data-readaloud="1"]` / `button[data-readaloud-speed="1"]`，幂等且无残留时不碰 DOM。
- 锚点是 `button[aria-label="复制"]`，没有就用栏内第一个 `button`。
- 取文范围必须是 `[class*="assistant-row"] [data-conversation-selectable]`：
  **用户气泡也有 `[data-conversation-selectable]`**，裸查会读到用户消息。
- 取文必须读**活节点** `innerText`：clone 后 `innerText` 会退化成 `textContent`、丢段落分隔
  （实测 live 1376 字 / 29 行 vs clone 1389 字 / 42 行）。
- 播放态高亮**不读** `--color-primary`（当前主题实算为 `#fff`，改字色等于没提示）：固定用
  accent `#4f9cf9` 的背景 tint + 内描边，并同步 `aria-pressed="true"` 给读屏。

## 更新本仓之后（git pull）

常驻 watcher 是长驻进程：`git pull` 只换磁盘上的文件，**跑着的那份还是旧代码**。
要立刻生效，按命令行精确匹配结束后重武装（幂等）：

```powershell
Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
  Where-Object { $_.CommandLine -like '*readaloud-keys-watcher.py*' } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
& 'C:\Program Files\PowerShell\7\pwsh.exe' -NoProfile -ExecutionPolicy Bypass -File .\arm-watcher.ps1
```

不处理也会在注销重登（计划任务 `AtLogOn`）或 7 天超时重武装时自动切到新代码。

## 升级 ZCode 之后（自动自愈链）

官方升级（整包替换 `app.asar`）会同时抹掉 zusage 状态条与朗读键两条注入行。
自愈由常驻 watcher v3 完成，一般**无需手动重跑 `install.ps1`**：

```
计划任务 ZCode-ReadAloudWatcher（登录时 + 每小时；任务丢了就重跑 register-task.ps1 复现）
  -> arm-watcher.ps1（幂等武装：watcher 已在跑则跳过）
  -> readaloud-keys-watcher.py v3 常驻（tasklist 5s 轮询等 ZCode 完全退出）
  -> 退出后：版本门（pending 包版本 > 现役 asar 版本 = 换包未完成，5s 轮询等相等，
     900s 上限 fail-closed abort；update-info.json 不可解析 / 现役版本读不出 -> hold+告警）
     -> 等自动更新器静默（按可执行文件路径判定）-> 清残留 install_monitor
     -> 写盘前版本门（abort-only：朗读键 install 前、状态条 install 前各查一次，
        关了立即 abort，不等 900s）
     -> 装朗读键（消息操作栏按钮；先落地：它不自愈）
     -> 校验朗读键注入行（check；非零只记日志，重启与否只看 sha）
     -> 装 zusage 状态条补丁（带 ZUSAGE_MONITOR_QUIET=1，自愈时不弹黑窗）
     -> 对比 app.asar sha256
  -> 仅当 sha 真的变化才重启 ZCode（无变更不打扰）；轮后复检（客户端未跑时盯 asar
     身份 (size, mtime_ns) 5 分钟，变化再跑一轮、门照查；客户端复活即提前退出）；
     7 天超时退出，由任务重新武装
```

> **顺序不能反（2026-11-13 01:08 事故）**：那轮 zusage 状态条先占了 8 秒，轮到朗读键时用户
> 已重新拉起 ZCode -> `install` 退出码 2，本轮整轮作废。zusage 自带自愈通道（`hooks.json` 的
> SessionStart 在每个会话启动时检测未注入即修复，`patch_install.py` 拉起的 `install_monitor`
> 每 10 秒检测一次）、朗读键不会自愈，所以朗读键必须排最前。朗读键失败时状态条 install 直接
> 跳过，两个分支理由不同：**exit 2** = 客户端已在跑，那 8 秒是白等且必然失败；**非 0/2** =
> 安装本身失败（装完校验失败、权限、磁盘……），asar 状态未定，不再叠第二次 repack。
> `selftest` 里有下标顺序断言，以及 exit 2 / exit 1 两条「状态条 install 一次都没跑」断言
> 守住这一点。

### 静默期怎么判「更新器在跑」（按路径，不按进程名）

ZCode 3.18.0 的 `resources/app-update.yml` 是 `provider: generic` —— 走 **electron-updater**，
不是 Squirrel。更新器产物在 `%LOCALAPPDATA%\@zcodedesktop-updater\`（`installer.exe` 237MB、
`pending\ZCode-3.18.0-win-x64.exe`），所以 watcher 改用 `Get-CimInstance Win32_Process`
按 **ExecutablePath** 判定：

- 可执行路径在 `%LOCALAPPDATA%\@zcodedesktop-updater\` 下 -> 判为更新器在跑
  （目录名取自 `D:\ZCode\resources\app-update.yml` 的 `updaterCacheDirName: "@zcodedesktop-updater"`，
  读不到就用内置默认名，宿主改 appId 也不会失效）；
- 可执行路径在 ZCode 安装目录（由 asar 路径反推）且进程名属于
  `{Update.exe, elevate.exe, installer.exe, ZCode-*-win-x64.exe}` -> 判为更新器在跑
  （`installer.exe` 名字通用，所以**只在路径确实位于更新器缓存目录或 ZCode 安装目录时**才认）；
- `provider` 字段含 `squirrel` 时（历史布局）：可执行路径在 `%LOCALAPPDATA%` 下且进程名属于
  `{Update.exe, elevate.exe}` -> 判为更新器在跑。Squirrel 的产物在
  `%LOCALAPPDATA%\<appId>\app-<ver>\Update.exe`，既不在更新器缓存目录、也不在 ZCode 安装目录，
  只按上面两条会漏判。**非 squirrel provider 下这条规则不生效**（当前行为不变）；
- **读不到 `ExecutablePath` 的进程（SYSTEM / 受保护进程，本机 24 个）一律不判为更新器**：
  这类进程只计数上报（`NOPATH=<n>`，写进日志）。旧口径在这里按进程名兜底，而名单里
  `installer.exe` 是个通用名 —— 机器上只要有一个 SYSTEM 级同名进程，每轮都会判「更新器在跑」，
  等 180s 后 `abort-updater`，**自愈永久静默失效且只留一行日志**。真实更新器进程位于用户可读的
  更新器缓存目录，`ExecutablePath` 本就读得到；
- 其余进程一律不管：旧的 `tasklist` 全表子串匹配 `"update.exe"` **既盯不到真更新器**
  （真更新器叫 `installer.exe`），**又会被 `GoogleUpdate.exe` / `DropboxUpdate.exe` 之类误命中**，
  白白中止 180s；
- 查不到 / 出错 -> 保守按「更新器在跑」处理（宁可不装，也不与安装器并发改 `app.asar`）。

> **连续在跑会告警（不静默卡死）**：上面最后一条 fail-closed（查不到/出错按「在跑」）的失败模式
> 是「永久静默」——若探测持续异常（探测过宽、CIM 挂了），自愈会无声地一直不生效，而每轮只留一行
> 日志。watcher 因此记着「连续判定为在跑」的轮数，**连续 3 轮**就追加一条告警：
> 「更新器探测连续 N 轮判定为在跑：可能是更新器真的在跑，也可能是探测过宽/CIM 异常导致自愈静默，
> 请检查」——两种可能都写上，不替你下结论；某轮判定为「不在跑」即清零。

### 轮询 5s

`tasklist` 全量查询实测 1.6-2.5s，2s 名义周期实际约 4s，日均约 2.16 万次进程表枚举 —— 改成 5s。

### 双开防护

重启前会**再查一次客户端**：从杀 ZCode 到重启之间的窗口里，用户若自己拉起了客户端，
watcher 只记日志「客户端已自行启动，不重复重启」，不再拉第二个窗口。
（跨进程独占锁是另一道防线：第二个 watcher 实例立刻退出。）

### 陈旧大文件只记录不删

每轮开始会记录 `D:\ZCode\resources\` 下 `app.asar.zusage.tmp`、`app.asar.orig`、
`app.asar.readaloud-stage` 的存在与大小（各 300-400MB 级），**watcher 一律不删**：
`app.asar.orig` 是插件的回滚备份（比现役 asar 旧一个月），既不能删，也**绝不可当恢复源**
（见上文「三条硬规则」第 2 条）。删不删由人决定，watcher 只报账。

### 安装失败不许往下走

`patch-readaloud.py install` 的退出码只有 0（装好）和 2（客户端又在跑）能继续；
其它退出码（装完校验失败、权限、磁盘……）一律**中止本轮**：不跑 check、不动 asar、不重启 ——
此时 asar 可能处于半截状态，重启等于把坏包送给用户。

设计行为：**开机/武装时若 ZCode 本来就没在跑**，v3 会直接装补丁，sha 有变化就顺手拉起 ZCode。

手动兜底（计划任务丢失 / 想立即武装 / 想离线验证决策链）：

```powershell
# 计划任务丢了/被系统清理 -> 重跑注册脚本复现（幂等，已存在则更新）：
& 'C:\Program Files\PowerShell\7\pwsh.exe' -NoProfile -ExecutionPolicy Bypass -File .\register-task.ps1
# 武装（幂等，重复跑安全）：
& 'C:\Program Files\PowerShell\7\pwsh.exe' -NoProfile -WindowStyle Hidden -File .\arm-watcher.ps1
# 或直接前台跑 watcher / 离线自检决策链：
& "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe" .\readaloud-keys-watcher.py
& "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe" .\readaloud-keys-watcher.py selftest
```

`state/entry-pristine.json` 记的是上一版的入口指纹（按 asar 路径分键），`remove` 时对不上会提示「asar 已被官方升级，属正常」，
不影响剥离。

---

## 自检（离线，不需要重启 ZCode）

```powershell
# 下面的 D:\ZCode\... 均为本机示例路径，请按实际安装位置替换
# （或先设 $env:ZCODE_EXE / $env:READALOUD_ASAR）

# 1) 重打包自检：in-order 源判逐字节相等 + 只入口偏移变化；out-of-order 源
#    （官方 4.1.2 同款形态，载荷序 ≠ 头序）改判结构不变量（integrity 审计 +
#    逐文件字节比对 + 新偏移连续单调）；注入行不变量 + 入口语法
python patch-readaloud.py selftest

# 2) 语法（ESM 要用 .mjs 副本）
Copy-Item readaloud-loader.cjs  .\tmp-loader.mjs
Copy-Item readaloud-renderer.js .\tmp-renderer.mjs
node --check .\tmp-loader.mjs
node --check .\tmp-renderer.mjs
$zcode = if ($env:ZCODE_EXE) { $env:ZCODE_EXE } else { 'D:\ZCode\ZCode.exe' }
$env:ELECTRON_RUN_AS_NODE=1; & $zcode --check .\tmp-loader.mjs
$env:ELECTRON_RUN_AS_NODE=1; & $zcode --check .\tmp-renderer.mjs

# 3) 副本 asar 上演练 install → check → remove
$asar = if ($env:READALOUD_ASAR) { $env:READALOUD_ASAR } else { 'D:\ZCode\resources\app.asar' }
Copy-Item $asar .\tmp-probe\asar-lab\app.asar
python patch-readaloud.py install --asar .\tmp-probe\asar-lab\app.asar
python patch-readaloud.py check   --asar .\tmp-probe\asar-lab\app.asar
python patch-readaloud.py remove  --asar .\tmp-probe\asar-lab\app.asar

# 4) 倍速按钮 DOM 断言（Playwright + 本机 Chrome，不碰 ZCode、不跑真实 TTS）
python renderer-speed-test.py
```

> 演练副本请放在临时目录并事后删除（每个 ~374MB）。

## 排障

| 现象 | 排查 |
|---|---|
| 按钮不出现 | CDP：`document.querySelectorAll('button[data-readaloud]').length`；再看 `window.__readaloudVersion`、控制台 `[readaloud]` 日志。若日志说 `no injectable window`，检查窗口 URL 是否含 `app.asar/out/renderer` |
| 按钮出现但点不出声 | `window.__readaloudDebug.counts()` 看 `ttsReady`；`curl "http://127.0.0.1:<port>/health?t=<token>"`；`python -c "import edge_tts"` |
| 提示「合成超时」 | 单块超过 25 秒被 loader kill（504），本条已自动切系统音；下一次点击会先重试 `/health`，恢复后回到神经音色 |
| 只有机械音 | python 没找到或没装 `edge-tts`；看主进程日志 `[readaloud] no usable python`；设 `READALOUD_PYTHON`。若之前神经音能播、后来一直机械音，点一次新消息会触发 `/health` 重试，恢复即回神经音 |
| 按钮时有时无 | React 重渲染会冲掉注入节点，靠 `MutationObserver` 补回（150ms 合并 / 800ms 上限）；若长期缺失看 `needsWork()` 是否被内容判定挡住 |
| 客户端起不来 | 入口语法坏了：`python patch-readaloud.py check`；`remove` 需要能进系统，必要时从别的机器拷回同版本 `app.asar`（**不要**用 `.orig`） |
| `install` 报「ZCode 正在运行」 | 完全退出（任务管理器里确认无 `ZCode.exe`）再跑 |
| `check` 退 3 / NOT-INSTALLED | 官方升级把 `app.asar` 整包换掉了：重跑 `install.ps1` 即可，不是损坏 |

## 热迭代

改完 `readaloud-renderer.js` **不用重装 asar、也不用重启 ZCode**：loader 每 2 秒 `watchFile`，
mtime 变化后**直接对每个现存窗口调 `injectInto()`**（绕过 `attach()` 的已 hook 短路），
注入前缀会先执行 `window.__readaloudDispose()` 摘掉旧实例再装新的。日志会打印实际注入的窗口数：

```
[readaloud] renderer changed, hot re-injected into 1 window(s)
```

没有窗口匹配注入门控（URL 不含 `app.asar/out/renderer`）时不会谎报，只会打印
`no injectable window matched the URL gate`；写到一半/语法坏掉的中间态会打印
`the new source failed to load/parse; not re-injecting` 并保留旧实例（`new Function(src)` 预校验）。

注意：热重载只覆盖 `readaloud-renderer.js`。**改 `readaloud-loader.cjs` 必须重启 ZCode**
（主进程代码），且客户端必须已经加载了带本版热重载逻辑的 loader——从旧版升级过来时，
先重启一次让新 loader 上电。

也可以手动（在 DevTools 控制台）：

```js
window.__readaloudReload()      // 重建按钮 + observer，返回 {version, buttons}
window.__readaloudDispose()     // 摘掉按钮 + 断开 observer + 停止播放
```
