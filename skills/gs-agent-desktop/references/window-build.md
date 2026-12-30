# Windows x64 原生窗口快照与后台控件操作

## 随包版本

CC Switch 安装整个技能目录。对 Windows x64 Python 3.11+，直接使用[默认入口](../SKILL.md)或 `NativeControls()`。首次打开适配器时，以脚本自身位置为基准查找 [gs_agent_window.dll](../bin/windows-x64/gs_agent_window.dll)，验证文件 SHA-256 及 ABI 7，不搜索当前工作目录或 PATH，不接受外部环境指定 DLL。升级时更新整个技能，并关闭仍持有旧库的脚本进程。安装本身不执行 DLL。

| 项目 | 内容 |
| --- | --- |
| 文件 | `bin/windows-x64/gs_agent_window.dll`，5,863,936 字节，Windows x64，未签名 |
| SHA-256 | `b2b75b2315f5dc3538b4068dec43af160cffa3efee48f890aebead334da7acec` |
| 快照补丁 SHA-256 | `60415ae48aab1c8e83d2cc58f94ba8ef08ad3b71a34f4abf8469e439fdcc1bb7` |
| 控件补丁 SHA-256 | `fc162e93ad3fdd485e3a5c08788d068e462a16cac12a17799afffbe168c21b0b` |
| 基线 | Vercel agent-desktop 1.4.1，Rust 1.89.0 MSVC，`release-ffi` |
| 许可和修改 | [Apache 2.0](../bin/windows-x64/LICENSE) · [修改与依赖声明](../bin/windows-x64/THIRD-PARTY-NOTICES.txt) · [Rust 标准库声明](../bin/windows-x64/COPYRIGHT-library.html) |

这是 Praxis GS 基于上游的独立构建。只从可信仓库安装。摘要可发现文件缺失、损坏或脚本与库版本不一致。若脚本和库同时被替换，单靠随包摘要无法证明来源。系统策略拒绝加载、运行库缺失或平台不支持时应报告错误。不要关闭保护、忽略校验或重放已派发的操作。

## 能力边界

[上游 v1.4.1 快照入口](https://github.com/vercel-labs/agent-desktop/blob/e00ed7ab4b53e5dbbe2a01600783b33ca97fbd29/crates/ffi/src/commands/snapshot.rs#L98-L110) 在构造 `SnapshotArgs` 时将 `window_id` 固定为空。[本地补丁](../scripts/window_snapshot.patch) 给同一实现增加两个独立的 Windows 导出，原有 `ad_snapshot` 和 ABI 7 的签名保持不变。

```c
AdResult ad_gs_snapshot_window_v1(const struct AdAdapter *adapter, uint32_t hwnd, char **out);
AdResult ad_gs_inspect_window_v1(const struct AdAdapter *adapter, uint32_t hwnd, uint8_t depth,
                                const char *root, uint32_t timeout_ms, char **out);
```

传入非零 HWND。第一个入口以 `w-<十进制 HWND>` 调用上游窗口快照，深度 10，紧凑模式，仅交互控件。沿用原有快照命名空间和引用持久化，返回完整的命令响应。失败时也要用同一库的 `ad_free_string` 释放非空输出。Python 接口已负责释放、线程归属检查和响应校验。

第二个入口提供[任务观察](task-flow.md)。保留容器、控件和边界，深度 1 至 64，超时 1 至 60,000 毫秒。传入空指针获取整窗，或用同一窗口最近一次整窗观察中已确认的引用读取子树。重新核对返回的所有者。原生提供方可能仍需遍历整窗。

每次请求只接受一个目标。脚本在取快照前后检查进程号，核对应用名、窗口、完整性和控件唯一性。[控件补丁](../scripts/inactive_controls.patch) 为固定摘要的随包库增加以下入口。原有 ABI 7 导出保持不变。

```c
AdResult ad_gs_execute_control_v1(const struct AdAdapter *adapter, const char *ref_id,
    const struct AdAction *action, uint32_t hwnd, uint32_t pid, char **out);
AdResult ad_gs_set_mixed_v1(const struct AdAdapter *adapter, const char *ref_id,
    uint32_t hwnd, uint32_t pid, char **out);
```

只接受带快照标识的引用、非零窗口 ID 与进程号，通用动作入口仅接受点击、勾选和取消勾选。`mixed` 使用独立入口明确设置手动或自动三态框为混合状态，不循环切换。沿用上游按引用执行的目标解析、可操作性检查、交互锁和超时。窗口与引用来源不符时拒绝，不自动滚动寻找不可见控件。输出的释放方式与快照相同。

每次遍历重新判断根元素。UI Automation 报告框架为 `Win32`、根窗口有原生句柄、根窗口和首个子窗口都属于提供该元素的进程时，使用上游已有的批量请求按元素读取本次遍历需要的属性。无需维护应用名、标题或窗口类清单。没有子窗口、信息不足、进程不符或其他框架时沿用上游的提供程序判断。

属性不会跨请求复用。读取策略不授予操作权限，目标复核、交互锁、后台送达和勾选后验证保持原样。混合框架的窗口可能只对部分控件获益。遇到读取异常先停止并核对当前状态，再决定后续使用哪一种构建。

### 后台操作的限制

在含原生子窗口的界面上，上游动作有时会使非活动窗口短暂进入前台。随包 DLL 在派发时读取[线程状态](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-getguithreadinfo)。线程内另一个顶层窗口活动时拒绝。目标在线程内活动时，普通控件保留上游路径，三态框、同编号按钮和自绘按钮仍需额外验证。没有原生子窗口时不支持 `mixed`。

下表适用于目标线程没有活动窗口和键盘焦点的情形，以及上述需要额外验证的按钮。要求目标窗口在系统后台、未最小化、无捕获或菜单交互，控件同进程实例、同线程、可见且启用。通常只接受直接子控件。对名称可验证的特殊按钮，允许属性页多一层直属的 `#32770` 子对话框，外层也须为 `#32770`。每次通知前重查父子关系、控件句柄、编号、样式和同编号的兄弟控件。

| 控件 | 派发和核对方式 |
| --- | --- |
| 普通、默认或可验证的自绘按钮 | 自绘按钮要求原生 `Button`、[BS_OWNERDRAW 样式](https://learn.microsoft.com/en-us/windows/win32/controls/button-styles)及可核实的名称。只向直接父窗口发送一次 [BN_CLICKED](https://learn.microsoft.com/en-us/windows/win32/controls/bn-clicked)。返回 `verify_effect` 后独立核对应用结果。 |
| 手动或自动二态复选框 | 比对 UI Automation 与原生状态。手动型由父窗口处理通知，自动型先用 [BM_SETCHECK](https://learn.microsoft.com/en-us/windows/win32/controls/bm-setcheck) 设置状态再通知。双重读回一致才报告 `state_verified`。 |
| 自动或手动三态框 | 区分未选、选中、混合。`BS_AUTO3STATE` 支持 `check`、`uncheck` 和 `mixed`。`BS_3STATE` 的前两项由应用处理一次通知。手动框设置 `mixed` 时只发 [BM_SETCHECK](https://learn.microsoft.com/en-us/windows/win32/controls/bm-setcheck)，避免额外点击改变状态。`control_state_only` 仅确认控件读回，应用模型可能未同步。两种读回须一致，已处于目标状态时不发通知。 |
| 同一父窗口下编号重复的按钮 | 按名称操作时，需快照、实时可访问名称和原生标题能唯一确定同一个 `Button`，并核实同编号的其他按钮。`BN_CLICKED` 以子窗口句柄作为 `lParam`，不按编号猜测目标。应用可能只使用编号，因此还要核对相邻控件和实际效果。 |
| 垂直滚动条行箭头 | 沿 UI Automation 父链确认标准滚动条，向直接父窗口发送一次 [WM_VSCROLL](https://learn.microsoft.com/en-us/windows/win32/controls/wm-vscroll)。独立核对滚动位置。 |

不切前台、不移动鼠标、不模拟按键。应用处理通知时仍可能主动弹窗或激活，操作期间要监测前台事件。未知、超时或部分完成均先核对实际结果，不回滚或再点一次。同编号同名控件和自绘滚动区域须使用下方独立入口。禁用或身份不明时停止。其他摘要的自建库、官方 DLL 和批处理脚本沿用 Python 的保守检查。

### 明确指定的子窗口和自绘区域

```c
AdResult ad_gs_surface_v1(const struct AdAdapter *adapter, uint32_t root, uint32_t pid,
    uint32_t child, const char *app, uint32_t op, uint32_t line, const char *expected, char **out);
```

先用 `--targets` 读取整窗快照和合格的原生子窗口。常规观察请求使用 `op=0`、`line=0` 和空指针 `expected`。Python 根据应用、进程实例、窗口及父链、控件身份、矩形和文档标识等生成 `target`。滚动位置是可变状态，不计入这个目标标记。手动三态框将当前状态计入标记。单独的画布采样观察使用 `op=0`、`line=1` 和空指针 `expected`，将画面摘要计入标记。标记只用于再次匹配，没有授权含义。预检不发送写入请求。调用方式见 [SKILL.md](../SKILL.md)。

写入时重新读取目标。重名控件仍要求完整快照，有效的同名同角色同编号候选和实际同级控件必须相符。指定手动框或画布时直接观察子窗口，并核对 UI Automation 元素、应用、进程、根窗口、父链和实时状态。取本次完整原生观察值作为 `expected` 传入 DLL，DLL 在交互锁和上游前台监测下再检查一次，包含此时的滚动位置。写入只接受下表的命令，无法从外部指定任意消息。超时、布局变化或读回不符时不重试。

| 目标 | 指令和限制 |
| --- | --- |
| 同编号同名的原生按钮或复选框 | `op=1/2/3/4` 分别为点击、勾选、取消、混合。需要明确的子窗口身份及完整名称，`line=0`。拒绝同名且矩形相同的目标，不能用遍历顺序区分。 |
| Scintilla 自绘内容 | `op=5/6` 按从零开始的文档行折叠或展开。检查折叠头、展开状态和下一行可见性。`op=7` 指定第一条可见显示行。行号受文档行数限制。自动换行、已折叠内容和靠近末尾的位置可能无法按指定数值定位。见 [Scintilla 折叠](https://www.scintilla.org/ScintillaDoc.html#SCI_FOLDLINE)和[显示行](https://www.scintilla.org/ScintillaDoc.html#SCI_SETFIRSTVISIBLELINE)。 |
| 有标准垂直滚动条的自绘窗口 | `op=8/9` 表示向上或向下一行，`line=0`。仅接受可验证的无子窗口窗格、文档、组或自定义控件。核实 `WS_VSCROLL`、范围、边界和实际位置变化方向。参见 [WM_VSCROLL](https://learn.microsoft.com/en-us/windows/win32/controls/wm-vscroll)。 |
| 应用管理的手动三态框 | `op=10`，`line=0/1/2`。要求无同编号兄弟的 `BS_3STATE`、非空名称和可无歧义编码的编号，支持有符号 16 位编号。只允许 0 → 1 → 2 → 0 的单步转换，已满足时不发通知。向实际父窗口发送一次 `BN_CLICKED`，由应用更新控件。复核完整身份、原生状态与 UI Automation。 |
| Scintilla 文本像素位置 | `op=11`，`line = x \| (y << 16)`，两个客户区坐标均为 0 至 32767。两次用 [SCI_POSITIONFROMPOINTCLOSE](https://www.scintilla.org/ScintillaDoc.html#SCI_POSITIONFROMPOINTCLOSE) 确认同一位置，仅允许单一空选区且无虚拟空格。用 [SCI_SETEMPTYSELECTION](https://www.scintilla.org/ScintillaDoc.html#SCI_SETEMPTYSELECTION) 定位，复核位置、锚点及窗口和文档标记。 |
| 未知规则的手动三态框 | `op=12`，`line=0`。限定独立编号的手动三态复选框。应用接收一次通知后，DLL 检查真实的原生及 UI Automation 新状态和原有身份，报告变化的值。Python `advance` 强制在前后读取同一对象的应用模型。不传目标状态，不假定二态或三态的顺序。 |
| 无可引用对象的自绘画布 | `op=13/14` 向上或向下请求滚动一行，`line=0`。只对显式选择的叶子子窗口采样，复核画面和线程状态后向它发送一次 [WM_VSCROLL](https://learn.microsoft.com/en-us/windows/win32/controls/wm-vscroll)。不要求标准滚动条或 UIA Scroll。 |

只有确认宿主采用该循环时才使用 `--cycle-to`。不要在 `control_state_only` 后假定应用数据已同步。Python 的 `read_model` 可在派发前后独立读取宿主数据，详见 [SKILL.md](../SKILL.md)。调用方负责保证读取的是同一对象。前值不符则不发通知，后值不符或不可读时返回未知，不能重试。仅 `notification_verified` 不足以证明持久化。没有把任意回调或消息开放给命令行。

像素复核使用有超时限制的单独工作线程，通过 [PrintWindow](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-printwindow) 的 `PW_CLIENTONLY` 读取目标客户区，无桌面截图回退。只允许可确认身份的窗格、组和自定义叶子窗口，排除受保护进程和密码控件。宽高各 96 至 4096 像素，总计至多 8,388,608 像素。原始像素和行指纹不输出。观察需要授权，不应使用敏感内容做测试。

忽略四周 4 像素和透明度。滚动前两次确认相同画面，滚动后再次确认稳定。要求重叠行指纹整体相等、重叠区至少有 12 种不同行、方向正确并且只有一种可能的位移。最大位移为 384 像素和有效高度三分之一中的较小值。数据变化、滚动到底或看不到位移时可能已经执行，不能自动重发。该检查证明可见内容移动，不能确认应用内部的滚动行号。

没有可验证命令或状态的像素区域仍不支持任意点击。软件可在通知后弹窗、改变选区或自行激活，调用方须检查应用侧效果。

### 按图案选择的范围

观察和写入沿用 `ad_gs_surface_v1`。原有命令和 ABI 保持不变。图案匹配的只读查询在 `expected` 中传递 JSON，写入仍在原有交互锁和前台检测内完成。

| 调用 | 输入与验证 |
| --- | --- |
| `op=0, line=2` | `{"region":[x,y,width,height]}` 只在指定客户区取样。返回不透明的 `mark`。同线程保留最近 16 个不同样本的特征摘要，不缓存原始像素。Python 只接受当前适配器上下文获取的标记。 |
| `op=0, line=3` | 用 `{"before":a,"after":b}` 指定一对已观察的样本。两个样本必须来自相同应用名及窗口类，尺寸相同，中心一致且局部外观不同。定位唯一的中心图案，校验整个未选样本。结果绑定两个样本、位置、进程实例、根窗口标题摘要、完整客户区画面和目标线程焦点。 |
| `op=15, line=0` | 只接受前一步的完整观察结果。在锁内重新定位并复核当前画面。只有目标匹配且未检测到鼠标按键或修饰键按住时，才向该窗口发送一次 [WM_LBUTTONUP](https://learn.microsoft.com/en-us/windows/win32/inputdev/wm-lbuttonup)。不发送按下、移动、双击或系统级输入。 |

像素选择只支持至多 2,097,152 像素的指定叶子窗口。样本宽高各 24 至 192。只比较可见颜色，保留边缘。中心 16 × 16 区域须有一行含至少 6 种颜色。先按该行过滤，候选超过 512 处即拒绝。中心和整个局部图案按摘要精确匹配。第二份相同中心即使边框不同也会导致拒绝。标记只用于匹配，不能证明用户已授权，也无法自动判断应用是否按释放事件完成选择。

请求发出后，同一位置须匹配目标外观，且两次读取客户区画面一致，窗口与焦点身份不变。仅确认局部图案，不保证应用内部数据、画面其他区域或持久化结果。需要独立读回。若应用不处理单独的释放消息、画面未更新或出现未确认结果，不重放。只提供显式 Python 调用，默认预检。

### 单样本定位与完整按键序列

同样使用 `ad_gs_surface_v1`。仅在已确认目标会被动处理后台消息、不会激活窗口或发起系统拖放的情况下执行。Python 要求 `background_safe=True`，默认预检。它是调用者对处理方式的声明，无法约束第三方代码。

| 调用 | 输入与验证 |
| --- | --- |
| `op=0, line=4` | `{"region":[x,y,width,height]}` 观察指定叶子子窗口的一处图案。宽高各 32 至 192，整个客户区至多 2,097,152 像素。返回样本标记。 |
| `op=0, line=5` | `{"sample":key,"delta":[dx,dy]}` 在同应用名、同窗口类的当前客户区寻找唯一图案，返回区域、中心与终点。Python 点击省略 `drag_by`，底层位移为零。拖拽的最大轴向位移为 8 至 512 像素，平移后的样本也必须在客户区内。 |
| `op=16/17, line=0` | 点击或直线拖拽。只接受上一步的完整观察结果，绑定窗口、进程实例、父链、标题摘要、线程焦点、当前画面和位移。交互锁内重新观察，发送前再次核实。 |

单样本和原有双样本方式独立。线程内最多保存 16 份单样本的颜色统计，Python 仅接受当前适配器取得的样本。用积分图计算 10 × 10 网格的分区平均颜色，按总色差下界排除不可能命中的区域。在 75% 至 150% 内按 5 个百分点粗搜，候选附近用 1 个百分点和像素步长细搜。放缩造成局部边缘变化时，高对比图案还须满足合并分区的色差和去均值相关性要求。低对比、候选过多、多个分离区域相似或超时即停止。只有重新取得的完整窗口信息和整帧摘要都相同，才复用上次对同一样本的定位。返回的区域是匹配估计，不能用来测量系统 DPI。有限步长和特征相似性可能导致漏检或误定位，执行前必须检查位置。无法识别被画布自己遮住的图形。

定位只给出中心。发送一次 [WM_LBUTTONDOWN](https://learn.microsoft.com/en-us/windows/win32/inputdev/wm-lbuttondown)，拖拽时按客户区坐标发送带左键标志的 [WM_MOUSEMOVE](https://learn.microsoft.com/en-us/windows/win32/inputdev/wm-mousemove)，每轴每步至多 16 像素。最后发送一次 [WM_LBUTTONUP](https://learn.microsoft.com/en-us/windows/win32/inputdev/wm-lbuttonup)。不移动系统指针，不主动激活或强制捕获。按下前要求没有鼠标按键、修饰键或现存捕获。中途核对归属、目标线程、焦点、指针与前台，遇到异常停止移动。若仍能确认目标和输入条件，尝试在最后确认的位置结束按下。超时、窗口消失或输入冲突可能使序列不完整。应用自身可能改变焦点，[后台捕获有系统限制](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-setcapture)，不要用于未知交互逻辑、跨窗口操作、系统拖放或破坏性动作。

执行后要求两次读回画面一致，窗口与焦点身份不变。点击要求中心附近至少 6 个像素发生明显变化，返回 `local_change`。拖拽要求起点与终点均有足够变化，终点中心区域与原图逐像素比较。为容纳缩放后合成时的舍入误差，最多允许 2% 的像素有差异，每个颜色通道的差值最多为 1。通过后返回 `translation_verified`。两种结果都只证明外观，不能证明业务效果和持久化。由调用者独立验证应用状态。动作可能送达但读回不符时报告 `unknown`，禁止自动补发。

## 可选构建

需要 Git、带 Windows SDK 的 MSVC x64 构建工具和 Rust 1.89.0 MSVC 工具链。以下 PowerShell 示例从技能根目录开始，在可信的独立空目录中构建。先将 `$buildRoot` 设为这个目录的绝对路径。在新 PowerShell 会话中执行，环境变量只对当前会话有效。首次构建可能需要联网下载锁定依赖。

```powershell
$ErrorActionPreference = 'Stop'
$patch = (Resolve-Path -LiteralPath '.\scripts\window_snapshot.patch').Path
$controls = (Resolve-Path -LiteralPath '.\scripts\inactive_controls.patch').Path
if ((Get-FileHash -LiteralPath $patch).Hash -ne '60415AE48AAB1C8E83D2CC58F94BA8EF08AD3B71A34F4ABF8469E439FDCC1BB7') { throw 'Unexpected snapshot patch' }
if ((Get-FileHash -LiteralPath $controls).Hash -ne 'FC162E93AD3FDD485E3A5C08788D068E462A16CAC12A17799AFFFBE168C21B0B') { throw 'Unexpected control patch' }
$src = Join-Path $buildRoot 'agent-desktop'
if (Test-Path -LiteralPath $src) { throw 'Use a fresh build directory' }
git -c core.autocrlf=false clone --depth 1 --branch v1.4.1 --single-branch https://github.com/vercel-labs/agent-desktop.git $src
if ($LASTEXITCODE -or (git -C $src rev-parse HEAD) -cne 'e00ed7ab4b53e5dbbe2a01600783b33ca97fbd29') { throw 'Wrong source' }
if (@(git -C $src status --porcelain --ignored).Count) { throw 'Expected a clean checkout' }
git -C $src apply --check $patch
if ($LASTEXITCODE) { throw 'Cannot apply patch' }
git -C $src apply $patch
if ($LASTEXITCODE) { throw 'Patch failed' }
git -C $src apply --check $controls
if ($LASTEXITCODE) { throw 'Cannot apply control patch' }
git -C $src apply $controls
if ($LASTEXITCODE) { throw 'Control patch failed' }
$source = Join-Path $src 'crates\ffi\src\commands\snapshot.rs'
if ((Get-FileHash -LiteralPath $source -Algorithm SHA256).Hash -ne '31B93748C6F6F20F90E76B08E43C130923608979420E3197A898967D4AFEEF04') { throw 'Unexpected snapshot source' }
$cache = Join-Path $src 'crates\windows\src\tree\walk\cache.rs'
if ((Get-FileHash -LiteralPath $cache -Algorithm SHA256).Hash -ne 'A6A143D8189AD399327CEBE249E1286287EE63BA3DFC77F43E81EF270D0A293A') { throw 'Unexpected cache policy' }
$env:CARGO_TARGET_DIR = Join-Path $buildRoot 'target'
$env:CARGO_PROFILE_RELEASE_FFI_OPT_LEVEL = '3'
$env:CARGO_PROFILE_RELEASE_FFI_LTO = 'false'
$env:CARGO_PROFILE_RELEASE_FFI_CODEGEN_UNITS = '8'
$env:CARGO_HOME = Join-Path $buildRoot 'cargo'
$env:CARGO_ENCODED_RUSTFLAGS = @("--remap-path-prefix=$buildRoot=/build", "--remap-path-prefix=$env:USERPROFILE=/user", '-Clink-arg=/Brepro') -join [char]31
Push-Location -LiteralPath $src
try {
    cargo +1.89.0 build --locked --profile release-ffi -p agent-desktop-ffi --target x86_64-pc-windows-msvc
    if ($LASTEXITCODE) { throw 'Build failed' }
} finally {
    Pop-Location
}
$built = Join-Path $env:CARGO_TARGET_DIR 'x86_64-pc-windows-msvc\release-ffi\agent_desktop_ffi.dll'
$output = Join-Path $buildRoot 'gs_window_ffi.dll'
[IO.File]::Copy($built, $output, $false)
Get-FileHash -LiteralPath $output -Algorithm SHA256
```

使用 `release-ffi` 保留上游的 Rust 异常捕获边界。随包版本在独立目录中使用锁文件离线构建，并映射构建路径。工具链、依赖或系统差异可能改变输出摘要。另行构建时独立审核和记录哈希，不要覆盖官方 DLL 或用待加载文件生成自己的校验值。上游源码与许可见 [agent-desktop](https://github.com/vercel-labs/agent-desktop/blob/v1.4.1/LICENSE)。

维护随包版本时，同步更新 DLL、脚本固定摘要、此页和许可材料。检查 `cargo tree --locked --target x86_64-pc-windows-msvc -p agent-desktop-ffi --edges normal` 的变动及 Rust 工具链版权文件。对安装后的真实副本复测加载、快照、动作和后台焦点。

## 另行构建时的调用

从技能的 `scripts` 目录导入。调用者提供可信 DLL 的绝对路径、事先记录的哈希和已确认的目标。示例只预检，不执行写入。

```python
from native_controls import NativeControls

with NativeControls.from_window_build(dll_path, sha256=pinned_sha256) as desktop:
    for window_id, pid in confirmed_windows:
        result = desktop.single(window_id, app_name, "check", label, expected_pid=pid)
        if "error" in result:
            raise RuntimeError(result)
```

多窗口时仍逐个调用。确需执行且已有授权时再传 `apply=True`。预检与实际执行各取一次新快照。点击返回 `verify_effect` 时独立核对实际效果。需要会话、追踪或硬超时隔离时使用官方 CLI。

## 本版实测

### 第三方软件实测

Windows x64，agent-desktop 1.4.1 官方 EXE 与本页随包 DLL。表中为中位数 / P95（毫秒），P95 用最近秩。每项以独立状态读数判定成功。应用和测试环境预热另计。原版每步获取新快照和引用，随包版在同一进程复用适配器、复核目标。这里包含两种调用方式的成本。拒绝和无可比后台动作的项目不计算提速。

| 场景 | 原版 | 随包版 | 中位耗时变化 |
| --- | --- | --- | --- |
| RisohEditor 唯一名称及编号 | 645.9 / 687.3，24/24 | 363.4 / 373.2，24/24 | 降低 43.74% |
| wxGlade 手动三态框，应用决定下一状态 | 942.5 / 995.5，24/24 | 315.2 / 324.7，24/24 | 降低 66.55% |
| RisohEditor 同窗、同编号、同名 | 24 次歧义拒绝，0 次误选 | 347.1 / 354.3，24/24 | — |
| wxPython 缩略图，双状态定位和选择 | 无可选子项 | 384.1 / 388.6，24/24 | — |
| wxPython 隐藏滚动条，验证位移 | 无滚动动作 | 355.9 / 365.7，24/24 | — |
| wxPython 单样本定位，六档缩放 | 只有 SetFocus | 31.5 / 65.7，48/48 在 2 像素内 | — |
| wxPython 调色板，定位和完整点击 | 只有 SetFocus | 354.0 / 359.5，24/24 | — |
| wxPython 图片，定位和完整拖拽 | 只有 SetFocus | 401.6 / 405.3，24/24 | — |
| wxPython 缩放图片，定位和完整拖拽 | 只有 SetFocus | 405.2 / 446.0，8/8 | — |

**同窗复选框。** [RisohEditor 6.2.4 便携版](https://github.com/katahiromz/RisohEditor/releases/tag/6.2.4) 自身的[资源测试对话框](https://github.com/katahiromz/RisohEditor/blob/6.2.4/src/MMainWnd_Command.cpp)加载特制的 .res 文档。界面运行于原版 RisohEditorPortable64.exe 进程内。两项都直接隶属于同一对话框，类名 Button、原生 ID 107、标签 Preview。上下两项的 HWND 和矩形不同。两次重新启动软件，交替顺序，逐次读取两个原生勾选状态。原版快照按边界匹配正确引用后，动作被 AMBIGUOUS_TARGET 拒绝，中位数 276.3 毫秒。确认两项都未改变后独立测量随包版。实际软件负责加载资源、创建控件和处理消息。重复内容来自测试文档，未将其称为软件内置设置。

**可比操作。** 另一份资源只把第二项改为 Guides、108。两版都完成 24 次，随包版中位耗时降低 43.74%。[wxGlade 1.1.1](https://github.com/wxGlade/wxGlade/blob/58ea93724aa12c0c68cdf1ee5ac3890c105da766/new_properties.py#L707) 加载两份独立计算器项目，使用内置复选框标签兼容选项。用原版 click 与随包 advance 对照。不给 DLL 指定目标值或顺序。分别核对 Name arg 控件、应用属性、原有序列化器输出的项目 XML 及另一窗口。两版进入混合态均为 8/8，全部转换的中位耗时降低 66.55%。观察的是内存模型和序列化结果，不包括重启后的持久化。

唯一编号和三态项目交换调用顺序。三态两边都含独立业务数据核对。首次目标发现另计，同名同编号为 89.7 至 90.6 毫秒，手动框为 198.7 至 219.5 毫秒。

**画布验证。** 使用 [wxPython 4.2.5 官方示例](https://github.com/wxWidgets/Phoenix/tree/640ed28b3d0fa2ade76359743f28bea658ce6bd8/demo)及其真实事件处理代码，另加测试宿主、数据、缩放和独立观察。它们是第三方库示例，不代表所有应用都支持这种消息。

- ScrolledThumbnail 两个窗口、两个图案、两轮，按 75%、90%、100%、110%、125%、150% 缩放。每个图案只需一份参考。48 次中 20 次命中精确中心，24 次偏 1 像素，4 次偏 2 像素。重复图案拒绝。原有双状态选择另外核对选中集合和通知。ScrolledWindow 隐藏滚动条后，每次的正负 20 像素位移与应用视口一致。
- PyColourChooser 观察按下与释放，核对应用 RGB 和另一窗口。DragImage 观察按下、7 次移动、释放，检查应用对象的实际坐标。另将位图按 75%、90%、125%、150% 缩放，保留原有处理程序，使用 5 次移动完成平移。核对另一窗口、系统指针和鼠标捕获。单次耗时含重新定位，不含初次采样。点击和常规拖拽参考采集的中位数分别为 11.9 和 16.1 毫秒。
- 17 轮完成的样本合计 176/176 次随包操作，另有 48 次只读定位、86 次保护性拒绝、8 次预检。测量期间前台事件和 12,651 次轮询均未发现目标成为前台。启动准备期记录到 44 次目标前台事件。**另有一次中断**，唯一编号对照在运行原版期间停止，已记录 22 条。756 次轮询中有 14 次命中目标为前台，前台事件为 0，原因未定。保留该轮记录，另起完整的一轮对照。中断轮未纳入上表，不能据此保证零抢焦点。
- 独立追加的 ComboBox 示例中，两项控件含一项无名称。核对原生选择索引及 UIA 的值，后台选项切换 4/4。首次启动因存在多个窗口在派发前停止。改为等待唯一、身份已确认的窗口后独立复测。

### Electron 离线节点任务

本机使用 Electron 28.3.3 加载自建离线页面，含 20 个同名的分组名称输入框、独立素材和提示词。这个用例只验证公开的可访问性结构和事件，未实测即梦、LibTV 或线上项目。原版为本机 1.4.1。不得与其他设备的 1.3.1 结果混算。

| 任务 | 原版 CLI | GS 新进程 | GS 复用 | 复用相对原版 |
| --- | --- | --- | --- | --- |
| 查找窗口，12 次 | 60.6 / 71.9 | 143.4 / 147.6 | 9.6 / 10.1 | 约 6.33 倍 |
| 深度 20 整窗快照和定位，12 次 | 355.8 / 381.7 | 391.8 / 546.0 | 239.3 / 279.5 | 耗时降低 32.8% |
| 替换一个组名并回读，20 次 | 1111.8 / 1198.4 | 925.9 / 1046.5 | 767.0 / 808.3 | 耗时降低 31.0% |
| 20 次写入用时之和 | 22.66 秒 | 18.81 秒 | 15.47 秒 | 耗时降低 31.8% |

上三行单位为毫秒，中位数 / P95。三种方法轮换顺序。查找和快照均 12/12 成功，每次快照均定位到 20 个名称框。写入均 20/20 成功，计时包括操作前后快照，另用独立页面状态及输入事件校验。单次 Python 启动仍有开销。复用下的快照仍是主要成本。

另测带检查点及依赖的批量任务。改名 7 个后暂停，恢复后写入 13 个，再执行相同计划为 0 次写入。三次共 46 份快照、17.02 秒，含三轮检查。输入事件每个目标仅一次。独立提示词叶子修改后两个素材引用保持不变。歧义、未授权前台和不支持的后台弹出选项均未派发。没有观察到测试窗口获得前台。前台授权和用户输入冲突使用模拟回归覆盖，未做真实前台输入测试。

### 可选的 Windows 回归测试

在仓库根目录、可交互的 Windows x64 桌面上运行。使用系统的 .NET Framework 4.x C# 编译器在临时目录构建两个同进程、同名的测试窗口。测试检查通知次数、相邻窗口、勾选状态和窗口激活消息，覆盖三态框、同编号同名按钮、实际自绘的按钮和自绘滚动区域，同时核对跨窗口目标、二态框混合请求和手动框的应用侧拒绝。两个窗口各有一个单独维护应用状态的手动框，分别按逆序三态和二态切换。核对每条通知、应用值和相邻窗口。两张独立自绘画布还会分别记录单次释放以及完整点击中的按下和释放消息。A 完成选择，B 故意忽略，验证一次送达后停止。默认测试发现会跳过这项实机测试。

```powershell
$previous = $env:GS_DESKTOP_LIVE_TEST
$env:GS_DESKTOP_LIVE_TEST = '1'
try {
    python -B -m unittest -v test_native_controls.InactiveWindowTests
} finally {
    [Environment]::SetEnvironmentVariable('GS_DESKTOP_LIVE_TEST', $previous, 'Process')
}
```
