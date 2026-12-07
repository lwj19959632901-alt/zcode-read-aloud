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

### 1. 本工具自身禁止任何 `.tmp` / pending 待替换路径

ZCode 的自动更新走 `resources/app-update.yml` 里的 generic feed。若安装时把包写成
「待下次启动替换」，某次自动更新之后再启动，**旧 asar 会覆盖新版本** —— 整份客户端降级。
所以本工具在检测到 `ZCode.exe` 进程时**直接拒绝**，提示先退出；不存在「稍后自动完成」的分支。

> 适用范围：本规则约束 `patch-readaloud.py` / `install.ps1` **自己的**安装路径。
> 「升级 ZCode 之后」分支①经 zusage 待换包发布是**受控例外**：zusage 侧有来源指纹门
> （`_same_stamp(ASAR, source)`）+ 发布时显式传 `source=sidecar["source"]`，
> 底包与现役不一致即 fail-closed，不会把旧包洗白成新待换包。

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

本目录**没有常驻进程**（watcher 已退役，见下节）：`git pull` 换完磁盘文件即生效大半——

- `readaloud-renderer.js`：loader 每 2 秒 `watchFile` 热重载（见「热迭代」），不用重启；
- `readaloud-loader.cjs`：主进程代码，**必须重启 ZCode** 才上电；
- `patch-readaloud.py` / `install.ps1` / `uninstall.ps1`：下次调用即用新代码。

## 升级 ZCode 之后（修复配方）

官方升级（安装器整包替换 resources 树：`app.asar` 与 `glm/zcode.cjs` 都在内）会抹掉
zusage 状态条与朗读键两条注入行；引擎阈值补丁另等 zusage 上游登记发版（见分支①末尾注）。

> **退役声明（2026-12-08）**：常驻 watcher v3 与计划任务 `ZCode-ReadAloudWatcher` 已按用户裁决
> 退役（2026-12-04 看门狗任务全清在先），本仓不再提供 watcher / 武装 / 注册脚本。
> 修复改走 **zusage `install_monitor` 单通道**（4.2.0 实测闭环）或退出窗口手动安装。
> zusage 自带自愈通道（SessionStart 检测未注入即修复 + `install_monitor` 退出窗口换包；
> 自拉起仅在有应用内「重启 ZCode」交接请求时发生）；
> **朗读键不会自愈**，必须靠下面两分支之一落地。

### 分支①：zusage 有待换包（`resources/app.asar.zusage.tmp` + sidecar json）——预注入双注入包

把朗读行预构建进 zusage 待换包，退出窗口由 monitor 一次换入双注入：

1. 复制待换包到 **ZCode 安装根之外、与待换包同盘**的独立目录作 stage，文件名钉死 `app.asar`。
   三个约束：zusage 发布走 `os.replace`，跨盘报 WinError 17；放在安装根的子目录会被
   `is_live_target` 判为现役（guard 运行中拒绝）；命名 `app.asar.readaloud-stage` 会撞
   补丁器自己的中间 stage 名（`STAGE_NAME`）被先 unlink，源副本被删、repack 必败。
2. `python patch-readaloud.py install --asar <stage>`（guard 只拦「现役 + 运行中」，stage 放行）；
3. 经 zusage **官方外部发布入口**移交（journal + 原子换名 + 指纹重算，**不要手改 sidecar json**）：

   ```python
   import json, sys
   from pathlib import Path
   sidecar = json.loads(Path(r"<ZCode resources>\app.asar.zusage.tmp.json").read_text(encoding="utf-8"))
   sys.path.insert(0, sidecar["runtime"])   # 从 sidecar 记录的 runtime 目录 import，与 monitor 同源同版
   import patch_install as pi
   pi.set_runtime(sidecar["runtime"])       # 必须先调：INJECT_LINE/self_check 随 RUNTIME 随动，
                                            # 不调则对 runtime 形注入行假红
   assert pi.pending_tmp("install")         # 来源门：现役自 TMP 生成后漂移过 -> 此处 fail-closed
   assert pi.self_check(stage, expect=True)
   pi.publish_external_pending(stage, source=sidecar["source"], operation="install")
   # source 必须显式传 sidecar 原值：缺省取调用时刻现役指纹，会给陈旧底包盖「新来源」章，
   # 退出窗口换入旧包 = 客户端降级（watcher 时代版本门防的就是这类事故）
   ```

   非默认安装位另需 `pi.set_target(<asar 路径>)`。
4. 重启交接二选一：点 zusage ⚙ 更新页「重启 ZCode」（写交接请求，monitor 换包后**自拉起**）；
   或从托盘完全退出后**手动重开**（托盘退出不写交接请求，monitor 只换包、不自拉起——常态）。
5. 验收：asar 内 `readaloud-loader` / `token-usage-statusbar` 各恰好 1 条、
   `patch-readaloud.py check` exit=0、现役 asar sha = 发布指纹。
   重启后若又出现新待换包（zusage relay 等补链自建）：核其仍保双注入 1/1 后放行，属上游后续任务。

失败语义三段：

- **发布失败**：回滚还原前态并**清掉 stage**，需重建再发；
- **发布后、退出换包前官方更新落地**：monitor 来源门取消收尾、文件保留不换（不降级），
  朗读行不会落地且无自愈——等 zusage 重建待换包后重跑本配方；
- **已有 pending 为 remove**（用户显式卸载意图）：publish 拒绝，不覆盖。

monitor 等待期遇发布 journal 是 **Busy 续守**（本轮不收尾不取消、下轮重试），发布窗口无需停 monitor。

> 引擎阈值补丁（zusage 改 `glm/zcode.cjs`）不在本配方范围：它依赖 inject-main 加载 +
> ENGINE_TARGETS 指纹登记，未登记 = `unsupported_build`，等上游发版（`plugin_auto_update`
> 只拉 release，上游 main 已合 ≠ 生效），不本地硬改登记表。

### 分支②：无待换包（zusage 未装 / 已豁免 `/uninstall-overlay`）——退出窗口手动装

完全退出 ZCode（含托盘/后台）后跑 `patch-readaloud.py install`（最小路径），再重启。
此分支不依赖任何第三方插件在场。`install.ps1` 等价但额外要求某个 python 能
`import edge_tts`（否则 exit 1）；只修注入行用补丁器直调即可。

> **顺序教训（2026-11-13 01:08 事故，watcher 时代）**：退出窗口里 zusage 状态条安装先占了几秒，
> 轮到朗读键时用户已重新拉起 ZCode -> `install` 退出码 2 整轮作废。分支①把两行合进同一个包
> 一次换入，从结构上消掉了这个竞态；分支②手动装时若遇 exit 2，再退一次即可。
> `install` 退出码非 0/2 = 安装本身失败（校验/权限/磁盘……），asar 状态未定，**不许叠第二次 repack**。

### 陈旧大文件不自动删

`resources/` 下 `app.asar.zusage.tmp`、`app.asar.orig` 等 300-400MB 级文件一律不自动删：
`app.asar.orig` 是插件回滚备份（比现役 asar 旧一个月），既不能删，也**绝不可当恢复源**
（见上文「三条硬规则」第 2 条）；`app.asar.zusage.tmp` 是分支①的输入。删不删由人决定。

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
| `check` 退 3 / NOT-INSTALLED | 官方升级把 `app.asar` 整包换掉了：按「升级 ZCode 之后」两分支修复（有待换包走预注入发布，无则退出窗口重跑 `install.ps1`），不是损坏 |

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
