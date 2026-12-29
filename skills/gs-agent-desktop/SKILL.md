---
name: gs-agent-desktop
description: "在 Windows 上维护 Vercel agent-desktop，核对版本、诊断权限和调用耗时，优化后台点击与复选框操作并验证焦点和准确率。普通桌面操作沿用现有工具。"
---

# gs-agent desktop

先弄清用户要更新程序、核对操作说明，还是缩短某个任务的完成时间。三者可以分别验证。沿用任务已有的工具选择和操作权限。

## 版本与状态

- 用 `Get-Command agent-desktop -All` 确认当前入口。核对启动脚本指向的可执行文件。用 `agent-desktop version` 的 `data.version` 识别程序版本，外层 `version` 表示输出协议。若有多个副本，先明确客户端实际调用哪一个。
- 运行 `agent-desktop status`。记录返回的错误码和阶段。遇到 `PERM_DENIED`，区分状态文件所有者、目标程序权限和非交互会话。仅当错误指向状态目录时，检查 `AGENT_DESKTOP_HOME` 或默认的 `~/.agent-desktop`。若提示所有者不匹配，在子进程内将该变量指向当前用户拥有的全新绝对路径，保持其他条件不变再查。保留旧目录的权限和内容。新路径不会继承旧会话和引用。切换到它后重新观察。
- 状态能读，操作仍可能被交互锁拒绝。遇到 `lease_directory_untrusted` 或 `lease_integrity_denied` 时，核对本机返回的路径、进程权限和 `ProgramData` 下当前用户专属的锁目录。状态目录和锁目录分开管理。确认无占用、范围明确且获准后才处理旧目录，保留可恢复副本，让程序用日常账户重建。不要绕过锁或放宽访问权限。用独立测试窗口核对一次实际效果和前台焦点。
- 运行 `agent-desktop skills get desktop` 和 `agent-desktop skills get platform` 查看程序自带的说明。核对外部 Skill 的本地修改、管理来源和文件清单。比如 1.3.1 的两个技能还有 references 子目录，1.4.1 把说明收进了各自的入口。升级前要评估遗留文件与自定义链接，别覆盖用户的修改。
- 查更新时分别确认 npm 的 latest 标签和 GitHub 正式发布。来源不一致或查询失败时单列待核项。若获准升级，记录原版本和安装渠道，空闲时按原渠道固定目标版本，验证实际入口、状态与一项代表性任务。由原管理工具单独更新外部技能。回退时恢复上一版程序和匹配的说明。仅检查时不安装、不改客户端配置。

## 测量与改进

先选一个可以重复的任务，明确结果和不该变化的对象。分开测首次连接、命令启动、读取界面、等待应用、执行及复验。用相同窗口、输入、初始状态和缓存条件交替复测，列出耗时分布、失败和错选。只有调用耗时变短时，结论限于该环节。

- 已知目标时先试 `find`。大窗口可先看 `snapshot --skeleton` 再用 `--root` 看局部。比较输出大小和实测时间。返回更少的文字并不保证底层少遍历。界面变化后重新获取受影响的引用，多个同名窗口先查对应实例。
- 步骤固定、无需中途判断时才用 `batch`。逐项检查 `ok`、执行状态和未开始项。批处理不会自动撤销前面成功的动作。后一步需要使用前一步新建的引用时分开执行。能用明确状态判断完成时，用有期限的等待，保留超时证据。
- 操作可能已送达时先查结果。结合当前版本的 `disposition` 判断能否重试，避免二次提交或反向切换。前台输入、截图、剪贴板及跨权限操作仍受用户授权约束。验证目标程序的副作用，例如核对导出文件及未选对象。后台状态检查无法证明实际控件可用。

## 后台点击与勾选

在有操作授权的 Windows 窗口里选择最短的可验证路径。保留 agent-desktop 的默认后台语义操作、引用复核、交互锁和前台保护。不要添加 `--headed`、强制切前台、模拟鼠标或缩短保护时间。若应用自己抢焦点或只支持物理输入，停止并说明限制。

两个 Python 辅助脚本在派发前还会复核目标线程。包含原生子窗口时，目标须是其所属线程的活动窗口。线程活动窗口可以在系统后台。遇到 `inactive native window may take focus`、线程状态不可读或窗口失效就停止，这次尚未发送动作。不要改用其他命令绕开检查。只读预检只确认控件匹配。没有原生子窗口时沿用上游策略，应用自行弹窗或激活仍需独立监测。

1. 单个目标已有刚观察到的唯一引用，且窗口、会话及控件未变时，直接用 `click`、`check` 或 `uncheck` 加完整引用。界面明确显示已达目标时省去写入。状态不明时用指定目标状态的命令，避免反复 `toggle`。
2. 缺少引用时，先按窗口、角色和准确名称定位。单步可用 `find --window-id … --role … --name … --exact`，检查唯一且未截断。若需确认窗口归属或控件状态，用窗口快照。单个新目标通常没有批量收益。
3. 同一稳定窗口里有多个互不影响的低风险目标时，共用一次完整观察。若已有合格引用，直接构造 `batch --stop-on-error`。若按名称开始，可用下方脚本。弹窗、导航、提交、重建控件或需要判断上一步结果时，拆开操作，每步验证后重新定位。

### 按名称执行一组操作

[background_controls.py](scripts/background_controls.py) 适用于 agent-desktop 1.4.1 的 Windows 输出。先用下节方法确认 `$exe`，从目标窗口获取实际 `window.id` 和 `app`。以下示例只预检。仅在已获授权、确认互不影响且要实际执行时追加 `--apply`，执行时会重新预检。

```powershell
python -B scripts/background_controls.py --exe $exe --app 'Example.exe' --window-id 'w-1234' --independent `
  --action check 'Show preview' --action uncheck 'Show audio'
```

- 支持 `click` 按钮、`check` 和 `uncheck` 复选框，每次 1–8 个不同控件。多项需显式传入 `--independent`。脚本从同一次窗口快照中按角色和完整名称精确匹配。任一目标缺失、重名、不可用或引用异常时，整组预检停止。不会把窗口文本拼进命令执行。
- 输出 `results` 与输入同序。`planned` 仅预检。`observed_checked` 表示快照明确显示已勾选，省去本次写入。`already_in_state` 和 `state_verified` 分别表示程序确认无需操作或已达到指定状态。按钮的 `verify_effect` 需要再查应用结果。退出码 0 只表示脚本按计划完成。
- 退出码 2 时查错误。出现 `unknown` 或 `recheck_before_retry: true` 时，检查所有可能受影响的控件及实际结果，切勿重放整组。应用执行期间出现的新变化仍可能引起部分失败。

复测时交替执行逐条和合批路径，计入启动、观察和操作耗时。分开报告整组耗时、每步均摊值、真正的状态变化和免写次数。用应用侧事件或结果核对顺序、邻近控件及短暂激活。

### 在已有 Python 流程中连续操作

若自动化脚本已经在运行，按名称操作多组控件时，优先在同一进程中导入一次 `background_controls.py`，每组调用一次 `perform`。这样可省去每组启动 Python 的耗时。每次调用仍执行一次新的窗口快照，重新核对全部目标。原生 EXE 继续负责发送操作和保护前台。无需常驻服务。若只做一次操作或已有刚取得的唯一引用，沿用前面的单步路径。

以下示例假定已从该技能的可信 `scripts` 目录导入模块。`exe` 是已核对的绝对路径，`window_id` 来自本轮观察。默认只预检，实际操作时在已获授权的调用中传入 `apply=True`。

```python
from background_controls import perform

def preview_options(exe, window_id):
    report = perform(exe, window_id, "Example.exe",
                     [("check", "Show preview"), ("uncheck", "Show audio")],
                     independent=True)
    if "error" in report:
        raise RuntimeError(report)
    return report["results"]
```

返回值与命令行 JSON 一致。只传布尔值和本轮确定的动作列表。出现错误就停止后续步骤，保留报告。遇到 `verify_effect` 先查应用结果，确认后再发下一组。不要跨调用缓存引用或直接重试。

### 可选的 Windows x64 原生库

在 Python 中连续处理独立的单步请求时，可用 [native_controls.py](scripts/native_controls.py) 复用原生库和适配器。每步都重新观察、精确匹配，使用原生后台策略与交互锁。安装技能不会下载或加载 DLL。

- 已确认只有一个窗口时，用 `NativeControls(dll_path)`。观察和动作都在进程内完成。原生库按应用名观察，脚本核对返回的窗口 ID 与应用名。
- 多个窗口或实例使用官方发布版时，用 `NativeControls(dll_path, window_exe=exe_path)`。上游 ABI 7 的 `ad_snapshot` 无法指定窗口，按窗口读取的原始控件树也不生成可操作引用。这里直接通过 EXE 执行一次 `snapshot --window-id`，由 DLL 用该次快照的完整引用执行 `ad_execute_by_ref`，省去动作进程。不会先按应用名试探或切换焦点。
- 已有可信的[窗口扩展构建](references/window-build.md)时，可用 `NativeControls.from_window_build(dll_path, sha256=pinned_sha256)`。它直接在进程内按窗口 ID 观察并执行。对能确认归属的 Win32 控件容器，在一次遍历内按元素批量读取属性，跨调用仍取新快照。只接受显式提供的独立可信摘要，不自动选择新库或回退到其他模式。官方 DLL 不含此扩展。
- 需要会话、追踪、硬超时或进程隔离时，继续使用原有 EXE 方式。原生调用没有子进程超时隔离。使用原生接口期间保持工作环境和 `AGENT_DESKTOP_HOME` 不变。

1. Python 3.11+ x64，使用来自 [上游 1.4.1 正式发布](https://github.com/vercel-labs/agent-desktop/releases/tag/v1.4.1) 的 `agent-desktop-ffi-v1.4.1-x86_64-pc-windows-msvc.zip`。压缩包 SHA-256 为 `50482de964c1dc1365d19ab3123a7ad04d008eb3b450042409cd0e94470e746b`。在用户管理的可信目录解压，使用其中 `lib/agent_desktop_ffi.dll` 的绝对路径。脚本在加载前核对 DLL 哈希，随后校验 ABI 7 和动作结构大小。其他版本需重新审查和实测。
2. 官方 DLL 组合方式还需可信目录中的 1.4.1 Windows x64 原生 EXE 绝对路径。每次启动前校验其 SHA-256 为 `48a53a92809ea506985ae67d3961327474670964899307e0657ca65ae811192c`。扩展构建无需用 EXE 获取快照。
3. 两种选窗方式都要确认目标。先用 `list-windows --app` 列出候选，结合目标进程和文档上下文确认窗口。每步提供窗口 ID、应用 EXE 名和整数进程号 `expected_pid`。脚本在观察前后检查窗口归属。同进程窗口仍按各自窗口 ID 区分。窗口重建、文档切换后重新确认目标，单凭 PID 不能辨别文档。
4. 从技能的 `scripts` 目录导入。以下官方组合示例由调用者提供两个已核实的目标和程序路径，默认只预检。每次只提交一个动作，只有已获授权的操作才传 `apply=True`。

```python
from native_controls import NativeControls

with NativeControls(dll_path, window_exe=exe_path) as desktop:
    for window_id, pid in [(first_id, first_pid), (second_id, second_pid)]:
        result = desktop.single(window_id, app_name, "check", "Show preview",
                                expected_pid=pid)
        if "error" in result:
            raise RuntimeError(result)
```

5. 在同一线程和同一 `with` 块中顺序调用，逐次核对返回值与应用结果。返回含义和 `perform` 相同。点击返回 `verify_effect` 时必须独立确认。失败时不会切换到 EXE 自动重试。不要把适配器放进宿主应用的主线程。接口定义见 [上游头文件](https://github.com/vercel-labs/agent-desktop/blob/v1.4.1/crates/ffi/include/agent_desktop.h)。

### 单次操作的实机复测

在 Windows 上，后台脚本通过管道读取原生 EXE 的 JSON，启动时使用 [DETACHED_PROCESS](https://docs.python.org/3/library/subprocess.html#subprocess.DETACHED_PROCESS) 减少控制台开销。调用仍同步等待结果，保留原生交互锁和前台保护。启动失败、超时或结果无法解析时，先核对应用，不切换启动方式重发。

- 用已打开且处于后台的实际软件，在独立测试文档或可取消的对话框里操作。若要启动软件，单独记录启动期间的前台变化。应用启动稳定后确认窗口 ID、所属进程及原前台窗口。操作期间目标被激活就停止。
- 相同输入下每次只执行一个动作，交替先后顺序。计入一次完整观察，分列定位、动作和结果可见时的耗时，报告中位数、较慢样本及同组胜出次数。勾选和取消次数应相等，免写样本另计。
- 多窗口测试交替操作两个同名窗口，同步核对另一个窗口和相邻控件未变。用错误进程号、已关闭窗口和缺失控件验证操作会停止。同进程多窗口与多个进程分别报告。
- 通过软件自身可观察的变化核验。例如在 7-Zip 临时对话框里切换“压缩共享文件”，同时核对目标和相邻复选框。检查前台事件及操作前后的窗口，结束时恢复原选项并取消对话框。
- 分开报告目标命中和额外副作用。按钮可能在应用内部触发剪贴板变化。本机实测 Windows 字符映射表“选择”后，剪贴板序号发生变化。需要保留剪贴板时避开该操作。可按需只比较 [剪贴板序号](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-getclipboardsequencenumber)，发现异常先停止。序号变化本身无法确认最终内容或写入来源。

## 可选检查脚本

[check_desktop.py](scripts/check_desktop.py) 使用 Python 3.11+ 标准库。传入已确认来源的原生 EXE 绝对路径。以下示例适用于 Windows x64 的 npm 全局安装，在技能目录中执行。先对照实际启动脚本确认路径。

```powershell
$exe = Join-Path (npm prefix -g) 'node_modules\agent-desktop\bin\agent-desktop-win32-x64.exe'
python -B scripts/check_desktop.py --exe $exe
python -B scripts/check_desktop.py --exe $exe --online
python -B scripts/check_desktop.py --exe $exe --bench 12
```

默认检查版本和状态。`--online` 只查询 npm 与 GitHub 的公开发布信息，不上传本机结果。GitHub API 限流时再核对官方发布页的稳定标签，实际来源见 `github_source`。`--bench` 预热后交替执行同一组只读查询，对照逐条与批量的每一项数据。它不操作应用，也不衡量真实任务耗时。退出码 0 表示所选检查完成，是否有新版看 `update`。退出码 2 表示存在失败或无法验证的项目。

上游资料见 [安装说明](https://github.com/vercel-labs/agent-desktop/blob/v1.4.1/apps/docs/content/docs/installation.mdx)、[Windows 指南](https://github.com/vercel-labs/agent-desktop/blob/v1.4.1/skills/agent-desktop-windows/SKILL.md) 和 [批处理语义](https://github.com/vercel-labs/agent-desktop/blob/v1.4.1/apps/docs/content/docs/guides/batch.mdx)。操作参数以当前程序的帮助和内置指南为准。
