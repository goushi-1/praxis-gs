# Windows x64 原生窗口快照与后台控件操作

## 随包版本

CC Switch 安装整个技能目录。对 Windows x64 Python 3.11+，直接使用[默认入口](../SKILL.md)或 `NativeControls()`。首次打开适配器时，以脚本自身位置为基准查找 [gs_agent_window.dll](../bin/windows-x64/gs_agent_window.dll)，验证文件 SHA-256 及 ABI 7，不搜索当前工作目录或 PATH，不接受外部环境指定 DLL。升级时更新整个技能，并关闭仍持有旧库的脚本进程。安装本身不执行 DLL。

| 项目 | 内容 |
| --- | --- |
| 文件 | `bin/windows-x64/gs_agent_window.dll`，6,023,168 字节，Windows x64，未签名 |
| SHA-256 | `a306206d8349d19ccab64a6313270b9b57533810caeee9053acbd8eed0d55999` |
| 快照补丁 SHA-256 | `60415ae48aab1c8e83d2cc58f94ba8ef08ad3b71a34f4abf8469e439fdcc1bb7` |
| 控件补丁 SHA-256 | `fc162e93ad3fdd485e3a5c08788d068e462a16cac12a17799afffbe168c21b0b` |
| 批处理补丁 SHA-256 | `56a11596309be816fcd93f922ce4f9e66eb7d5e67beb516f85768b49140bb8a1` |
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

### 原生局部读取与批处理

在前两份补丁之后应用[第三份补丁](../scripts/task_batch.patch)，保留 ABI 7，增加以下独立入口。建议使用[任务接口](task-flow.md)提供的互斥、身份复核、检查点和结果验证。

```c
typedef uint32_t (*GsSeriesGate)(uint32_t index, uint32_t phase);
AdResult ad_gs_series_v1(const struct AdAdapter *adapter, uint32_t root, uint32_t pid,
                         const char *app, uint32_t mode, const char *input,
                         GsSeriesGate gate, char **out);
```

输入为不超过 256 KiB 的 UTF-8 JSON 对象，`rows` 1 至 32 项。输出为 `gs_series` 响应，释放规则与快照相同。写入时回调在原线程同步执行，禁止重入适配器或抛出跨语言异常。阶段 0 检查现场，1 记录待核实，2 记录已验证。仅在回调返回 1 时继续。已达目标时可跳过阶段 1。未收到完整回执时先核对检查点及应用。

| 模式 | 功能与限制 |
| --- | --- |
| 0 | 指定子窗口的标准自动复选框局部观察。原生状态与 UIA 须一致。 |
| 1 | 同一窗口内的自动复选框。先验证整组，每项发送前重查，逐项回读，最后再次验收。交互锁与前台监测覆盖整批和原有稳定期。 |
| 2 | 独立纯文本框。每项使用当前快照的完整引用，沿用原版严格重解析、后台策略和每次操作的交互锁。相邻两项复用一次观察。 |
| 3 | 最多 16 个字段。按自动化 ID 搜索，核对唯一匹配、名称、可见性、父链、进程和密码属性。结果只含字段标识、值和身份摘要，不提供可操作引用。 |

## 可选构建

需要 Git、带 Windows SDK 的 MSVC x64 构建工具和 Rust 1.89.0 MSVC 工具链。以下 PowerShell 示例从技能根目录开始，在可信的独立空目录中构建。先将 `$buildRoot` 设为这个目录的绝对路径。在新 PowerShell 会话中执行，环境变量只对当前会话有效。首次构建可能需要联网下载锁定依赖。

```powershell
$ErrorActionPreference = 'Stop'
$patch = (Resolve-Path -LiteralPath '.\scripts\window_snapshot.patch').Path
$series = (Resolve-Path -LiteralPath '.\scripts\task_batch.patch').Path
if ((Get-FileHash -LiteralPath $series).Hash -ne '56A11596309BE816FCD93F922CE4F9E66EB7D5E67BEB516F85768B49140BB8A1') { throw 'Unexpected series patch' }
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
git -C $src apply --check $series
if ($LASTEXITCODE) { throw 'Cannot apply series patch' }
git -C $src apply $series
if ($LASTEXITCODE) { throw 'Series patch failed' }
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

### 7-Zip 与 RisohEditor

同机对照 Windows x64 官方 agent-desktop 1.4.1 CLI、[上一轮 GS](https://github.com/goushi-1/praxis-gs/commit/d2154e8f233121e4763c17182da015680020b30e) 及本版随包 DLL。两轮交换顺序。表中显示中位数 / P95，单位毫秒。应用启动、首次定位、预热另计。CLI 每步取得新快照和唯一引用，前一版复用适配器逐项调用，本版复用适配器和已定位的控件组，使用检查点和最新状态回读。各列包含对应调用方式的进程成本。

| 任务 | 原版 | 上轮 GS | 本版 GS | 相对原版耗时减少 | 相对上轮耗时减少 |
| --- | --- | --- | --- | --- | --- |
| 7-Zip 23.01 单次勾选或取消 | 2058.03 / 2411.89 | 654.62 / 796.00 | 368.68 / 373.39 | 82.09% | 43.68% |
| RisohEditor 6.2.4 一批两项 | 1347.22 / 1414.48 | 758.56 / 792.01 | 443.78 / 459.11 | 67.06% | 41.50% |

- 7-Zip 同时打开两个独立进程、同标题的真实压缩对话框。三种方式各完成 24/24 次。每次检查“压缩共享文件”、同窗四个相邻选项及另一窗口的五个选项。恢复初值并取消，无压缩产物。首次发现四个样本中位数 226.50 毫秒。读取该状态各 12 次，CLI 793.02 毫秒，新版整窗 202.39 毫秒，局部读取 12.90 毫秒。
- [RisohEditor 便携版](https://github.com/katahiromz/RisohEditor/releases/tag/6.2.4) 的资源测试对话框加载独立 .res 文档，按钮逻辑由软件处理。两项为 Preview、Guides，原生编号 107、108。每种方式完成 24/24 批，共 48/48 项。逐组核对两个原生勾选状态，重用检查点未重发。首次发现两轮中位数 101.29 毫秒。
- 另测两轮 7-Zip 调度，A 的等待条件包含 B 完成标志。A 先读取，B 勾选，A 再观察后继续。每轮四次写入均正确，单列不计入性能样本。四轮正式测试合计 10,870 次前台轮询及事件监测，测量阶段未发现目标切到前台。启动准备时记录到 10 次目标前台事件。监测存在采样间隔，不能保证任何应用均不会激活。
- 试跑中，原版改变了 7-Zip 内部子控件焦点，初版缓存将其当成长期身份，后续命令在发送前被拒绝。已改为新命令重新读取内部焦点，同一命令中仍严格验证。试跑记录独立保留，不计入正式数据。

### 离线 Electron 节点用例

用 Electron 28.3.3 加载本地测试页。两轮正反顺序，观察树各 120 个节点、20 个同名输入框。它仅代表这个离线测试，未覆盖即梦、LibTV、线上保存或实际计费操作。

| 改名 20 组并验证 | 原版 CLI | 上轮 GS 通用批次 | 本版 GS 原生批次 |
| --- | --- | --- | --- |
| 第一轮 | 23.55 秒 | 16.20 秒 | 11.90 秒 |
| 第二轮 | 22.50 秒 | 16.99 秒 | 11.72 秒 |
| 两轮中位数 | 23.02 秒 | 16.59 秒 | 11.81 秒 |
| 每轮整窗观察 | 40 | 42 | 21 |
| 实际输入与正确值 | 40/40 | 40/40 | 40/40 |

同一计划中的独立纯文本框使用唯一 ID、名称、分组及旧值校验。三种方式均核对实时页面的输入事件、所有组名、两项素材及其他状态。新版总耗时相对原版减少 48.73%，相对上轮减少 28.85%。两次额外重跑已完成计划均未产生新输入。测试页面没有记录到窗口取得焦点。

- 单字段读取各 12 次。原版整窗 360.19 毫秒，新版整窗 241.96 毫秒，通用子树 234.96 毫秒，已定位的局部字段 53.84 毫秒。局部方式比新版整窗少用 77.75% 时间。首次建立字段定位两轮分别为 322.27 和 312.71 毫秒，适合反复观察。
- 同一份已读取的观察内反复定位 20 个名称框，24 组。上轮扫描中位数 20.740 毫秒，新版索引和缓存命中 0.199 毫秒。只计内存查询，不含重新读窗或派发。

上轮自绘画布、手动三态、同名控件的历史数据见[旧提交的测试说明](https://github.com/goushi-1/praxis-gs/blob/d2154e8f233121e4763c17182da015680020b30e/skills/gs-agent-desktop/references/window-build.md)。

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
