# Windows x64 原生窗口快照与后台控件操作

## 随包版本

CC Switch 安装整个技能目录。对 Windows x64 Python 3.11+，直接使用[默认入口](../SKILL.md)或 `NativeControls()`。首次打开适配器时，以脚本自身位置为基准查找 [gs_agent_window.dll](../bin/windows-x64/gs_agent_window.dll)，验证文件 SHA-256 及 ABI 7，不搜索当前工作目录或 PATH，不接受外部环境指定 DLL。升级时更新整个技能，并关闭仍持有旧库的脚本进程。安装本身不执行 DLL。

| 项目 | 内容 |
| --- | --- |
| 文件 | `bin/windows-x64/gs_agent_window.dll`，6,096,896 字节，Windows x64，未签名 |
| SHA-256 | `149ba0953dece30d7c8d98e3ecd8c36919841d14dca3184aff6557981069fab2` |
| 快照补丁 SHA-256 | `60415ae48aab1c8e83d2cc58f94ba8ef08ad3b71a34f4abf8469e439fdcc1bb7` |
| 控件补丁 SHA-256 | `fc162e93ad3fdd485e3a5c08788d068e462a16cac12a17799afffbe168c21b0b` |
| 批处理补丁 SHA-256 | `bbea954a25adf22c4407778904914cfa849412401e4f1d3fed20dc4c47a9c944` |
| 基线 | Vercel agent-desktop 1.4.1，Rust 1.89.0 MSVC，`release-ffi` |
| 许可和修改 | [Apache 2.0](../bin/windows-x64/LICENSE) · [修改与依赖声明](../bin/windows-x64/THIRD-PARTY-NOTICES.txt) · [Rust 标准库声明](../bin/windows-x64/COPYRIGHT-library.html) |

[窗口外框](window-placement.md)复用 ABI 7 的 [ad_window_op_exact](https://github.com/vercel-labs/agent-desktop/blob/e00ed7ab4b53e5dbbe2a01600783b33ca97fbd29/crates/ffi/src/windows/op.rs)。共 95 个 PE 导出，当前 Python 直接绑定 34 个。传入同线程适配器、已复制的精确窗口结构指针和按值传递的 40 字节 AdWindowOp，字段偏移为 0、8、16、24、32。用 0 调整大小，1 移动，3 对已授权且在前台的目标最大化。[上游 Windows 路径](https://github.com/vercel-labs/agent-desktop/blob/e00ed7ab4b53e5dbbe2a01600783b33ca97fbd29/crates/windows/src/system/window/window_op.rs)对移动和调整大小使用 SWP_NOACTIVATE、SWP_NOZORDER。ABI 7 的状态切换默认采用 headed 策略，可能激活窗口。后台最小化和还原改用系统 ShowWindowAsync，命令为 SW_SHOWMINNOACTIVE 和 SW_SHOWNOACTIVATE，不调用会切换前台的 SW_MINIMIZE 或 SW_RESTORE。返回后另核实实际外框。没有新增原生分配、DLL 补丁或第三方依赖。

[应用生命周期](application-lifecycle.md)直接复用现有 DLL。该阶段 Python 直接绑定 33 个。新增两处绑定，沿用 ABI 7 及 x64 的 96 字节精确窗口布局。上游 1.4.1 的 [启动入口](https://github.com/vercel-labs/agent-desktop/blob/e00ed7ab4b53e5dbbe2a01600783b33ca97fbd29/crates/ffi/src/apps/launch.rs)接受适配器、UTF-8 路径、无符号 64 位毫秒预算和单条记录的输出指针。沿用[上游 Windows 启动策略](https://github.com/vercel-labs/agent-desktop/blob/e00ed7ab4b53e5dbbe2a01600783b33ca97fbd29/crates/windows/src/system/launch.rs)。适配器所属线程读取结果，先复制成功字段或错误送达状态，进入调用后始终用 [ad_release_exact_window_fields](https://github.com/vercel-labs/agent-desktop/blob/e00ed7ab4b53e5dbbe2a01600783b33ca97fbd29/crates/ffi/src/windows/free_one.rs) 释放一次。列表借用的元素仍由列表释放。监测线程只读 Win32 输入和前台信息。未更换 DLL、补丁或第三方依赖。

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

**排查画布操作中断。** `raster_select`、`raster_gesture` 和 `raster_scroll` 进入原生操作后失败时，`results` 仍为 `["unknown"]`，`recheck_before_retry=True`。同一个 `POLICY_DENIED` 既可能发生在发送前，也可能发生在发送后的验收阶段。另看错误返回中的 `native_delivery`。

- `not_delivered` 表示 DLL 明确报告未送达。`delivered_unverified` 表示已送达但未核实效果，不能证明完整手势或应用状态已改变。
- `delivery_uncertain` 表示原生层报告送达不确定。`unknown` 表示缺少可靠或一致的错误证据。预检失败不会把读操作的证据当成写入回执。
- 均须停止并独立核对，不重发或改用前台输入。`move_motif` 保留该诊断和同时检测到的焦点冲突，继续按未确认动作暂停。测试中一次操作前后输入时间、指针或前台有变化，仅说明采样值不同，不能判定输入来源。

### 原生局部读取与批处理

在前两份补丁之后应用[第三份补丁](../scripts/task_batch.patch)，保留 ABI 7，增加以下独立入口。建议使用[任务接口](task-flow.md)提供的互斥、身份复核、检查点和结果验证。

```c
typedef uint32_t (*GsSeriesGate)(uint32_t index, uint32_t phase);
AdResult ad_gs_series_v1(const struct AdAdapter *adapter, uint32_t root, uint32_t pid,
                         const char *app, uint32_t mode, const char *input,
                         GsSeriesGate gate, char **out);
```

输入为不超过 256 KiB 的 UTF-8 JSON 对象，`rows` 1 至 32 项。输出为 `gs_series` 响应，释放规则与快照相同。写入时回调在原线程同步执行，禁止重入适配器或抛出跨语言异常。批次使用批次使用阶段 0 检查现场，1 记录待核实，2 记录已验证。模式 5 仅使用阶段 0 与 1，稳定复核由调用方完成。模式 5 仅使用阶段 0 与 1，稳定复核由调用方完成。仅在回调返回 1 时继续。已达目标时可跳过阶段 1。未收到完整回执时先核对检查点及应用。

| 模式 | 功能与限制 |
| --- | --- |
| 0 | 指定子窗口的标准自动复选框局部观察。原生状态与 UIA 须一致。 |
| 1 | 同一窗口内的自动复选框。先验证整组，每项发送前重查，逐项回读，最后再次验收。交互锁与前台监测覆盖整批和原有稳定期。 |
| 2 | 独立纯文本框。首尾整窗核对，中间逐项核对活动文档、运行时父链、旧值和写入后的稳定值。整批仅在同步调用内持有完整引用。沿用原版严格重解析、后台策略和每次操作的交互锁。 |
| 3 | 最多 16 个字段。按自动化 ID 或无 ID 的唯一名称查询，核对角色、可见性、可编辑性、父链、进程和密码属性。返回字段标识、值、运行时身份摘要以及是否符合直接编辑条件的 `direct`，不提供可操作引用。 |
| 4 | 只读定位自动二态框。要求明确的十进制 ID、完整名称和唯一 UIA 匹配。按子窗口、原生勾选状态及 UIA 状态复核后返回与模式 0 一致的记录。 |
| 5 | 仅一项，核对模式 3 的 `PROOF`、目标、旧值和新值。仅支持 CHROME UIA 框架下无 HWND 且可键盘聚焦的普通虚拟文本框。重新核实窗口及进程实例、标题、运行时父链、字段唯一性、可写状态和旧值，在交互锁与前台监测下调用一次 VALUEPATTERN。原生 `ELEMENT_MATCHES` 表示即时读数，须独立确认稳定性及所要求的保存证据。 |

模式 5 避免构造完整控件树和写入引用。UIA 提供方为了确认唯一性仍可能扫描窗口。模式 3 的身份摘要限当前任务使用，不能当作永久定位符或权限凭据。仅适用于已确认是普通文本的控件，拒绝受保护内容、子对象及对象占位符。拒绝或结果不确定时禁止改走其他入口补发。
| 5 | 仅一项，核对模式 3 的 `proof`、目标、旧值和新值。仅支持 Chrome UIA 框架下无 HWND 且可键盘聚焦的普通虚拟文本框。重新核实窗口及进程实例、标题、运行时父链、字段唯一性、可写状态和旧值，在交互锁与前台监测下调用一次 ValuePattern。原生 `element_matches` 表示即时读数，须独立确认稳定性及所要求的保存证据。 |

模式 5 避免构造完整控件树和写入引用。UIA 提供方为了确认唯一性仍可能扫描窗口。模式 3 的身份摘要限当前任务使用，不能当作永久定位符或权限凭据。仅适用于已确认是普通文本的控件，拒绝受保护内容、子对象及对象占位符。拒绝或结果不确定时禁止改走其他入口补发。

### 应用与主窗口诊断的构建依据

2C.3a 继续使用本页的 Windows x64 二进制、补丁和许可文件，未替换 DLL。新增绑定 `ad_list_apps` 与 `ad_app_list_count/get/free` 三个列表函数，共新增 4 个直接绑定。对照 ABI 7 的 [AdAppInfo](https://github.com/vercel-labs/agent-desktop/blob/e00ed7ab4b53e5dbbe2a01600783b33ca97fbd29/crates/ffi/include/agent_desktop.h#L772-L776)，x64 为 24 字节，字段偏移为 0、8、16。列表存活期间复制字符串，用原列表的释放函数收尾，失败同样释放。精确窗口仍用 v2，显式全局查询按[原接口](https://github.com/vercel-labs/agent-desktop/blob/e00ed7ab4b53e5dbbe2a01600783b33ca97fbd29/crates/ffi/include/agent_desktop.h#L2124-L2133)传空指针。

原生应用清单对应[有可列窗口的进程](https://github.com/vercel-labs/agent-desktop/blob/e00ed7ab4b53e5dbbe2a01600783b33ca97fbd29/crates/windows/src/system/app_ops.rs#L86-L130)，遵循[可见性筛选](https://github.com/vercel-labs/agent-desktop/blob/e00ed7ab4b53e5dbbe2a01600783b33ca97fbd29/crates/windows/src/system/window/window_ops.rs#L10-L19)和[受托管框架归属规则](https://github.com/vercel-labs/agent-desktop/blob/e00ed7ab4b53e5dbbe2a01600783b33ca97fbd29/crates/windows/src/system/window/frame_identity.rs)。Python 只补充 [Win32 只读证据](window-inventory.md)，不嵌入新的上游源码，不增加第三方运行依赖。进程快照及查询句柄各自用 `CloseHandle` 释放，枚举回调只在同步调用期间存活。

## 可选构建

需要 Git、带 Windows SDK 的 MSVC x64 构建工具和 Rust 1.89.0 MSVC 工具链。以下 PowerShell 示例从技能根目录开始，在可信的独立空目录中构建。先将 `$buildRoot` 设为这个目录的绝对路径。在新 PowerShell 会话中执行，环境变量只对当前会话有效。首次构建可能需要联网下载锁定依赖。示例按 LF 检出上游，再按 Windows CRLF 应用补丁。下方两份源码的 SHA-256 对应打补丁后的 CRLF 字节。

```powershell
$ErrorActionPreference = 'Stop'
$patch = (Resolve-Path -LiteralPath '.\scripts\window_snapshot.patch').Path
$series = (Resolve-Path -LiteralPath '.\scripts\task_batch.patch').Path
if ((Get-FileHash -LiteralPath $series).Hash -ne 'BBEA954A25ADF22C4407778904914CFA849412401E4F1D3FED20DC4C47A9C944') { throw 'Unexpected series patch' }
$controls = (Resolve-Path -LiteralPath '.\scripts\inactive_controls.patch').Path
if ((Get-FileHash -LiteralPath $patch).Hash -ne '60415AE48AAB1C8E83D2CC58F94BA8EF08AD3B71A34F4ABF8469E439FDCC1BB7') { throw 'Unexpected snapshot patch' }
if ((Get-FileHash -LiteralPath $controls).Hash -ne 'FC162E93AD3FDD485E3A5C08788D068E462A16CAC12A17799AFFFBE168C21B0B') { throw 'Unexpected control patch' }
$src = Join-Path $buildRoot 'agent-desktop'
if (Test-Path -LiteralPath $src) { throw 'Use a fresh build directory' }
git -c core.autocrlf=false clone --depth 1 --branch v1.4.1 --single-branch https://github.com/vercel-labs/agent-desktop.git $src
if ($LASTEXITCODE -or (git -C $src rev-parse HEAD) -cne 'e00ed7ab4b53e5dbbe2a01600783b33ca97fbd29') { throw 'Wrong source' }
if (@(git -C $src status --porcelain --ignored).Count) { throw 'Expected a clean checkout' }
git -c core.autocrlf=true -C $src apply --check $patch
if ($LASTEXITCODE) { throw 'Cannot apply patch' }
git -c core.autocrlf=true -C $src apply $patch
if ($LASTEXITCODE) { throw 'Patch failed' }
git -c core.autocrlf=true -C $src apply --check $controls
if ($LASTEXITCODE) { throw 'Cannot apply control patch' }
git -c core.autocrlf=true -C $src apply $controls
if ($LASTEXITCODE) { throw 'Control patch failed' }
git -c core.autocrlf=true -C $src apply --check $series
if ($LASTEXITCODE) { throw 'Cannot apply series patch' }
git -c core.autocrlf=true -C $src apply $series
if ($LASTEXITCODE) { throw 'Series patch failed' }
$source = Join-Path $src 'crates\ffi\src\commands\snapshot.rs'
if ((Get-FileHash -LiteralPath $source -Algorithm SHA256).Hash -ne '78A147724CF906AE8DEC08045A2A50DCE5A8259C2ABC41CF907E8577775F2B40') { throw 'Unexpected snapshot source' }
$cache = Join-Path $src 'crates\windows\src\tree\walk\cache.rs'
if ((Get-FileHash -LiteralPath $cache -Algorithm SHA256).Hash -ne '2E03CC9B468E2B2A9A9FCC4751B2D28C148125FFCB81691AD1DAE24D21ECAE1E') { throw 'Unexpected cache policy' }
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

多窗口时仍逐个调用。确需执行且已有授权时再传 `apply=True`。预检与实际执行各取一次新快照。点击返回 `verify_effect` 时独立核对实际效果。[只读接口与 ABI](read-only.md)列出当前可用范围。技能不提供外部会话、追踪或硬超时隔离，也不会启动其他程序补做。

## 本版实测

以下为此前任务层版本的历史测量，未涵盖新增只读接口。Windows x64，同机原版 agent-desktop 1.4.1、[上版 GS 852f663](https://github.com/goushi-1/praxis-gs/blob/852f663b3a164454a730bb8bacb24e19f3ce0aab/skills/gs-agent-desktop/references/window-build.md) 和本版。两版 GS 使用同一随包 DLL，变化集中在 Python 任务层。各组在同一应用窗口分块交替，另开隔离实例反转顺序。中位数 / P95，单位毫秒，P95 按最近秩计算。破折号表示没有做同轮对照。

| 项目 | 各组次数 | 原版 CLI | 上版 GS | 本版 GS | 原版耗时 / 本版耗时 |
| --- | ---: | ---: | ---: | ---: | ---: |
| VS Code 读取字段 | 12 | 482.766 / 622.267 | 53.903 / 73.541 | 54.391 / 82.770 | 8.88× |
| VS Code 编辑至界面确认，同组直接通过 | 11 | 1419.921 / 1631.854 | 686.201 / 1451.540 | 733.427 / 899.276 | 1.94× |
| VS Code 编辑至文件验收，同组直接通过 | 11 | 2604.686 / 2788.448 | 1400.091 / 1640.593 | 1448.062 / 1628.069 | 1.80× |
| VS Code 文件验收，含测试脚本追加核实 | 12 | 2606.002 / 3768.888 | 1402.305 / 1640.593 | 1423.970 / 1628.069 | 1.83× |
| 7-Zip 定位复选框 | 12 | 679.071 / 773.408 | — | 109.635 / 132.907 | 6.19× |
| 7-Zip 勾选或取消并验证 | 16 | 1674.054 / 2014.358 | — | 368.901 / 389.528 | 4.54× |

- VS Code 1.146.0 真实设置页，独立配置，原文和中文值交替。三组均读取 12/12 正确，写入最终均有 12/12 条正确的配置事件和完整 JSON，其他设置不变。首轮回读按各自流程直接通过的次数为原版对照 11/12、上版 12/12、本版 12/12。原版有一次读回原值，测试脚本追加 1.25 秒等待和独立核验，未补发。直接通过的两行对三组同时剔除这一组同方向配对。计入全部样本时，本版比原版对照耗时少 45.36%，比上版多 1.54%。
- 原版每个命令启动独立进程，测试脚本提供保存和最终核验。两版 GS 复用任务与 DLL。界面和保存均从定位开始计时，不能相加。未计应用启动、准备与初始化。对照反映整套流程，包含启动和回读方式的差异。
- 7-Zip 23.01 两个同名窗口。原版与本版各定位 12/12 次、操作 16/16 次正确。逐次独立核对两窗十项状态，退出前复原。GS 复用已定位面板并实时复核，原版每次重新获取引用。

### 首次编辑与连续任务

- 各另开两个独立 VS Code 配置，设置页打开后立即开始，不提前读取目标。原版两次首次快照仍为旧值，稍后均确认写入，含测试脚本额外等待约 4.10 秒。上版与本版各 2/2 直接完成，中位数分别为 1.50 秒和 2.00 秒。本版其中一次经历新值、原值、再次新值，另一次在首次读到新值前就有延迟。两个样本不足以推断长期成功率。
- 两个跨应用任务各连续执行十轮，每轮在 VS Code 写入并验证保存，同时在另一窗口操作 7-Zip。20/20 轮完成，共 40 个后台动作。第一组在编辑器延迟打开时使用 `wait_editor`，共 6 次完整只读观察，挂载后转局部取样。第二组直接进入首次编辑，不取整窗快照。两组首轮都在界面回退时先等待重新稳定，另 18 轮均在文件仍为旧值时完成 7-Zip 动作。后续 18 轮的整轮中位数为 1410.351 毫秒。
- 本版以上三类正式 VS Code 用例共 34/34 次编辑及保存通过。三次在同一编辑器观察到短暂回退，均通过只读复验继续。原版与上版的独立冷启动结果分列，未把跨应用任务算入三组直接对照。
- 独立设置 310 毫秒保存期限，超时后暂停，只读确认稍后仅保存一次。七个原生错误目标或不允许输入的用例都在派发前拒绝。正式测试期间共 11,901 次前台轮询，结合前台事件未检测到测试窗口被激活。启动准备另记 18 次目标事件。监测不能排除未捕获的瞬时变化。
- 本轮未测试即梦、LibTV 或云端保存。仅在直接编辑与本地 `SavedFile` 同时满足时对一次连续原值区间做限时复验。文件回滚、意外文本、身份不符、第二次回退和焦点冲突均停止。具体边界见[任务流程](task-flow.md)。

### 本次回归

默认 Python 测试 200 项通过，另 1 项 Windows 双窗口交互测试单独通过。新增 25 项离线测试。上版的补丁重建、Rust 回归、画布和旧版实测保留在[原生编辑记录](https://github.com/goushi-1/praxis-gs/blob/852f663b3a164454a730bb8bacb24e19f3ce0aab/skills/gs-agent-desktop/references/window-build.md)。本次没有修改原生补丁和二进制。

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

[物理坐标](physical-points.md)复用窗口枚举与现有像素 DPI 核验。通过系统 ClientToScreen 和 ScreenToClient 双向核对，结合 WindowFromPhysicalPoint 和 GA_ROOT 验证物理点的窗口归属。无新增 DLL 导出或第三方依赖。

控件级命中检查复用 [PR #14 的运行时父链读取](https://github.com/goushi-1/praxis-gs/blob/8cd1876eec36f55c0385241640d357f8e91b412f/skills/gs-agent-desktop/scripts/desktop_identity.py)。按 Windows SDK 10.0.26100 的 UIAutomationClient.h 调用 ElementFromPoint，POINT 按值传递。每次调用结束释放 COM 客户端、命中对象和运行时标识数组。没有新增随包 DLL 导出。

窗口悬停仅复用现有窗口和控件核验通路。前台指针按 Windows API 的物理像素读取和定位，调用方与目标的完整性比较参考上游 [Windows 权限判断](https://github.com/vercel-labs/agent-desktop/blob/e00ed7ab4b53e5dbbe2a01600783b33ca97fbd29/crates/windows/src/input/elevation.rs)。仅查询当前进程和目标进程的完整性级别。句柄按次关闭，不申请提权。随包 ABI 7 DLL、补丁和许可保持原样。

坐标移动复用上述物理坐标、控件命中和前台悬停实现。上游 [Windows 鼠标输入](https://github.com/vercel-labs/agent-desktop/blob/e00ed7ab4b53e5dbbe2a01600783b33ca97fbd29/crates/windows/src/input/mouse/mod.rs) 接受裸坐标且不核对目标窗口。GS 要求绑定具体主窗并重新核对实际命中。没有增加 DLL 导出、补丁或第三方依赖。
