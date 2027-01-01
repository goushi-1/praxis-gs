# 独立只读查询

使用 Windows x64、Python 3.11+ x64 和完整的 gs-agent-desktop 技能目录。示例从可信的 `scripts` 目录导入。在授权范围内观察，避免把应用标题、控件文本、引用及文档内容抄到共享日志中。诊断入口和分组脚本见 [SKILL.md](../SKILL.md)。

## 从显示器到窗口

```python
from desktop_task import DesktopTask, TaskError

def inspect_canvas(app, pid, window_id):
    with DesktopTask() as task:
        screens = task.displays()
        windows = task.exact_windows(app)
        matches = [r for r in windows if r["pid"] == pid and r["window_id"] == window_id]
        if len(matches) != 1:
            raise ValueError("请核对应用、进程和窗口")
        win = task.attach_exact(matches[0])
        surfaces = win.process_surfaces()
        view = win.inspect()
        groups = view.page({"role": "group"}, fields=("name", "id", "bounds"), limit=50)
        return screens, surfaces["scope"], groups["count"], groups["partial"], groups["virtualized"]
```

- `task.displays()` 每次重新枚举。返回显示器 ID、边界、主屏标志和缩放。边界按左、上、宽、高排列，允许负原点。此接口不采集图像，也不承诺跨屏坐标转换。
- `task.windows(app)` 保留原来的四字段输出。精确记录另有进程实例、线程、边界、焦点及可访问标志。用 Win32 进程创建时间与 DLL 实例交叉验证。附加时重新枚举，复核窗口、标题、进程和线程，观察时再检查身份和标题。遇到窗口关闭、标题变化、进程重启或身份不明，停止并重新核实。精确枚举中已消失的窗口在本任务内失效。同进程同线程在两次观察之间重用同一数值的句柄且标题一致时仍需应用侧文档身份。
- 精确附加后，`before_send` 回调结束到实际派发之间会再核对精确窗口、进程实例、线程和所绑定的标题。观察到标题或实例不符时，该窗口的观察令牌、游标和引用立即失效。即使标题随后恢复，旧引用也不能派发。此时检查 `window_changed / not_sent` 并重新核实目标。核验和系统派发之间仍存在时间间隔。
- `process_surfaces()` 只读该进程暴露的界面，会包括其他同进程窗口。返回 `surface_id`、`kind`、可选标题、项目数和未分类种类。顶层 `owner_window=None`。未分类或未返回不能证明弹窗不存在。严禁凭 PID、出现顺序或标题接管弹窗。

## 控件缺失排查

先核对精确窗口、文档和任务是否仍允许观察。下表用于只读诊断。暂停、接管、权限拒绝和未决动作仍遵守[动作回执与暂停恢复](task-flow.md#动作回执与暂停恢复)，不能用新观察解除限制。

| 现象 | 下一项只读核对 | 停止条件 |
| --- | --- | --- |
| 只返回前几行 | 看 `clipped` 和 `next_cursor`。在同一观察内以原筛选和字段续页。需要看同名按钮所在行时检查父级和相邻标签 | 游标失效就停止续页。看不到另一行不能证明按钮唯一 |
| 页面看完仍有节点未展开 | 看整窗的 `partial`、各节点的截断标记和读取深度。身份稳定且预算允许时，用更深的 `win.inspect(depth=...)` 重读整窗，从第一页开始 | 深度已到上限或仍有遗漏时报告覆盖不足。子树和可见项不能证明整窗唯一 |
| 刚打开的界面只有几个容器 | 保持窗口、深度和筛选相同，在任务时限内再读一次，比较内容区与就绪标记。与加深观察分开测试 | 两次相同只证明这两次读到的内容相同。持续空白、虚拟化或只有画布时保留未知 |
| 用户看到对话框，原窗口里查不到 | 核对 `process_surfaces()` 返回的类型和应用侧文档证据。菜单或弹窗可能单独暴露 | 无法证明归属、焦点冲突或权限受限时停止，不激活窗口、不提升权限 |

例如列表第一页有 12 个条目、`clipped=True`，增加读取深度不会替你取下一页。反过来，`clipped=False` 且 `partial=True` 时，当前结果已经翻完，底层观察仍有缺口。每次重新观察都丢弃旧引用和游标。记录深度、覆盖标志和原因即可，避免记录不必要的窗口文本。

## 能力查询

```python
def probe(win, field, old, new):
    return win.capability(field, "set_value", mode="background",
                          expected=old, value=new, plain=True, timeout_ms=2500)
```

`win.capability` 不发送动作，不激活，不创建授权，也不切换模式。默认检查后台路径。默认 `DesktopTask()` 允许观察和 `mode="read"` 预览，检查写入路径时会报告缺少写权限。在用户已授权的 `DesktopTask(write=True)` 中可核对该任务的实际前置条件。查询前台还要求匹配的现有授权。动作执行仍须按[任务流程](task-flow.md)重新核验身份、状态、交互条件和结果。

| status | 证据与处理 |
| --- | --- |
| `planned` | 只读预览匹配。不能据此判定后台支持。 |
| `available` | 此次检查的条件满足。检查 `requires_verifier`，执行时仍可能被原生策略或变化的状态拒绝。 |
| `unsupported` | 指定路径缺少技术能力。例如后台双击。不会自动改成前台。 |
| `policy_denied` | 策略拒绝、冲突或独立按下与抬起请求。停止，不绕过。 |
| `permission` | 任务写权限、前台授权或系统权限不足，或控件受保护。 |
| `insufficient_evidence` | 对象缺失、歧义、快照不完整、动作证据不足、物理命中未验证、只读超时或保存待核实。查看 `code`，只读核实。 |
| `unknown` | 存在未决派发或返回送达未知。读取实际结果和检查点，禁止重放。 |

对普通文本框，缺少可读旧值时返回 `insufficient_evidence / value_unavailable`，缺少 `SetValue` 证据时返回 `insufficient_evidence / action_not_advertised`。单独的可编辑状态不能代替操作能力证据。后台双击仍为 `unsupported`。

`probe_delivery="not_sent"` 只描述本次查询。发生未知送达时 `delivery="unknown"` 并要求 `recheck_before_retry`。恢复检查点遇到身份不符时，请分别查看本次请求的 `request_delivery` 与历史操作的 `previous_delivery`。原生策略拒绝与技术不支持分别映射，不能通过权限或策略错误推导自动降级。此阶段不提供自动前台回退。

## 预检与派发

`capability`、`capabilities` 和 `perform` 使用同一套引用动作条件。查询不会调用执行接口来试探。默认只读任务可预览，预览不评价写入策略。检查写入路线时才需要可写任务和对应授权。

| 字段 | 在当前观察上能够证明的内容 |
| --- | --- |
| `advertised` | 控件的动作列表包含该动作。列表缺失、无对应标记或尚未检查时为 `None`。 |
| `adapter_supported` | GS 适配器是否有这条技术路径。无法判断或未检查为 `None`。 |
| `window_ready` | 前台窗口与所选模式相符。未知或未检查为 `None`。系统权限和用户授权仍各自独立。 |
| `policy_checked`、`policy_allowed` | GS 的静态策略已有结论时分别报告是否已判断和是否允许。无法判断时为 `False` 和 `None`。 |
| `native_check_pending` | 仅 `available` 为真。实际写入仍要过实时身份、交互与 DLL 检查，查询不能预测原生最终结果。 |

例如，在已授权的可写任务中检查一个已定位的组合框。两个查询都不会展开它。

```python
def probe_disclosure(win, selector):
    req = dict(where=selector, verb="expand", mode="background")
    one = win.capability(**req)
    many = win.capabilities([req], view=win.latest)
    return one, many["items"][0]
```

- 非树项的后台展开、带弹层证据的点击、菜单操作及带对话框提示的按钮会被拦截。查看 `policy_denied` 对应的 `opens_popup`、`shows_menu` 或 `opens_dialog`。省略号属于保守风险提示，不能证明一定会弹窗。名称匹配的旧按钮和复选框入口也使用这项风险检查。折叠单独判断。系统任务管理器快捷键返回 `blocked_shortcut`。
- 折叠容器按名称选择时，若不能确定是否需要展开，返回 `selection_route_unverified`。树项滚动可能激活原生窗口，无法区分提供方时返回 `scroll_provider_unverified`。两者均为 `insufficient_evidence`。前台指针仍须独立命中证据。不可将任何拒绝解释成自动切换模式的许可。
- 实际请求独立判断。引用动作跨越 `before_send` 时，先绑定目标与祖先的运行时身份，回调后在原时限内重读整窗，重新定位并检查身份、动作条件、文本旧值和授权。即使两次投影一致，运行时证据不足也会拒绝。普通预检和无回调的快速编辑不增加这次读取。见[回调和断点](task-flow.md#回调和断点)。
- 派发前已确定的风险在回调前拒绝。回调后才出现的风险也必须在进入 DLL 前停止。异常的 `evidence` 给出原因，策略拒绝为 `policy_denied`，证据不足为 `unavailable`。本次均为 `dispatch_started=False`、`delivery="not_sent"`。进入派发后，单凭原生拒绝码不能证明没有送达。缺少可靠回执时按 `unknown` 暂停，禁止补发或切换路线。

## 同一观察批量预检

同一窗口做多项判断时，使用 `win.capabilities(requests, view=None, timeout_ms=3000)`。已有整窗观察且正在分页时显式传入该对象。原单项 `capability` 对符合前置条件的请求仍会重新观察，可能令原游标失效。

```python
def preview_fields(win, entries):
    view = win.inspect()
    requests = [
        dict(where=selector, verb="set_value", mode="background",
             expected=old, value=new, plain=True)
        for selector, old, new in entries
    ]
    report = win.capabilities(requests, view=view, timeout_ms=2000)
    return report["observation"], report["items"]
```

- 每批 1–256 个字典，必填 `where`、`verb`，可选 `mode`、`value`、`expected`、`plain`。不接受回调、瞬时引用、逐项超时或 `field_panel`。需要独立业务身份读取器时使用原单项接口。请求不授权、不激活、不发送。
- 按输入顺序返回与单项相同的判定结构。只读任务预览用 `mode="read"`。检查后台或前台需相应任务权限。保存待核实、暂停或送达未知时返回相应阻断结果，`observation` 为 None，不额外读树。
- 不传 `view` 时优先复用该窗口当前完整且深度足够的整窗观察。缺少时最多补一次。显式传入的对象必须属于本任务的同一个窗口对象且仍有效。子树、不完整、旧版或其他别名的观察不能替换成新观察继续。只读复用不会打断有效游标。
- 默认只读和可写任务都在读取整窗前记录前台窗口和最后输入时间。批量预检会把当时的读数与批次开始时及执行期间的读数核对。读数缺失或发生变化时，无论是否显式传入 `view`，均以 `input_conflict` 拒绝整批，撤销任务各窗口的旧观察、引用、游标和迭代器，不自动刷新。普通只读浏览仍可用。核实目标后重新观察，从第一页开始。
- `timeout_ms` 接受 1–60000 的整数，单位为毫秒。整批用高精度单调时钟 `time.perf_counter()` 设定一次截止时间。请求校验、整窗观察、阻断结果构建、逐项判断、最终身份核验和交付共用这一期限。原生读窗只接受整毫秒，返回后仍按原截止时间核验，超时不重试。
- 超时抛出 `TaskError`，错误码为 `timeout`，不返回任何结果，也不解除原有暂停、保存待核实或送达未知状态。处于这些阻断状态时始终不读窗、不激活、不发送。
- 单项缺失、歧义、缺证或未授权可逐项报告。窗口、权限或观察换代，以及原值不符等导致整批失效时抛出 `TaskError`，不交付半批结果。先检查原任务和当前窗口，不能拼接不同版本的页或绕过暂停。
- 已有观察只代表采样时的控件状态。应用可能在没有输入时自行更新。需要最新内容时先 `inspect()`。执行时仍须重新验证目标、旧值、交互条件和送达。批量预检不发放写入引用。

## 按观察分页和比较

```python
def exposed(view, root):
    q = {"parent": root}
    fields = ("role", "name", "description", "role_description", "subrole",
              "native_id", "automation_id", "available_actions", "bounds")
    cursor = None
    while True:
        page = view.page(q, fields=fields, limit=100, cursor=cursor)
        if page["partial"]:
            raise ValueError("先核实不完整观察")
        yield from page["items"]
        cursor = page["next_cursor"]
        if cursor is None:
            break
```

- 同一个 `View` 可直接用 `view.iter_query(q, fields=fields)` 遍历。每次分页 1–200 项。首屏 `differences` 比较全部匹配项，后续页省去重复比较。旧 `query` 默认返回最多 12 项，保留紧凑字段和原有响应结构。列表字段按包含全部给定项匹配。缺失的新字段为 `None`，不从名称或坐标补造。
- `partial` 标记原始观察不完整或子树被截断。分页的 `clipped` 说明这一页后还有结果。`virtualized` 依据来源标记返回 `True`、`False` 或未知的 `None`。可见树遍历完毕仍可能缺少未加载或屏幕外对象。换页不会要求应用滚动。
- 达到深度上限时，DLL 可能返回 `complete=True`，但节点的 `children_count` 大于实际列出的子节点数。计数无效或不一致也会标记该节点 `truncated=True`、整份观察 `partial=True`。仍可只读浏览，不能据此证明目标唯一或确认中断动作的效果。先用更深的整窗观察重新核对。原生紧凑快照遇到未展开分支会在派发前拒绝，不会自动重发。
- 已知虚拟化或仅暴露可见行时，`capability` 返回 `insufficient_evidence / virtualized`。直接执行也会在发送前停止。后续观察省略标记无法解除已知限制，须有完整整窗明确排除虚拟化。普通窗口从未出现该标记时仍可按原规则定位。只读投影和分页始终可用。
- 快速编辑、带文件保存的编辑、原生改名和复选框批处理在首次写入前自行检查整窗范围。当前窗口没有完整且深度足够的有效整窗观察时会重新获取。仅有局部读数、旧观察、子树或其他窗口别名的缓存都不能替代这一步。观察内没有虚拟化标记只能说明提供方未声明该限制，无法证明未加载的数据不存在。
- 任务暂停时，所有窗口及其不同深度、标题别名的观察一起失效。旧视图只作历史比对，不能续用引用、翻页或继续迭代。交还控制权后重新开始观察，已知的虚拟化限制仍然生效。能力查询若发现前后台冲突，会撤销缓存并报告策略拒绝，仍可继续只读查询。
- 编辑槽的控件 ID、名称、旧值、运行时身份甚至父链完全相同，也可能已经切换业务记录。明确为虚拟列表时，只有能从应用独立读取文档与业务记录标识的后台纯文本框，才可用[提供记录身份的 FieldPanel](task-flow.md)补充证据。单独传入没有这项证据的面板会返回 `insufficient_evidence / record_identity`。
- `id`、`id_kind` 和 `actions` 保留原意。`native_id` 形如 `{"kind":"automation_id","value":"field0"}`。仅在来源明确时提供 `automation_id`。受保护控件及后代隐藏名称、值、描述、引用等内容。可按 `window_id`、`pid`、`app`、`parent_role`、`parent_id`、`group_id`、`node_id` 和已有的 `parent/within/has/path/group` 限定范围。组和节点归属来自显式角色和祖先。
- `ref_id` 仅在同一观察中配对 `observation` 过滤，例如 `view.one({"observation": view.observation, "ref_id": ref})`。不得交给写操作或等待步骤。局部刷新只采用上一次有效观察给出的根引用，失效时重新核对整窗。刷新同一窗口、关闭任务、改变投影或选择器后不得续用游标。失效时丢弃未完成的整轮结果，从新观察开始。长期恢复使用文档身份和可重新核实的选择器。
- `a.diff(b,q)` 默认包含描述变化，限相同范围和深度。`basis="tree_position"` 仅标记树中该处出现差异，重排时无法据此认定对象。局部唯一 ID 也需独立核实。

## 画布候选

没有可靠图源时，给 [semantic_index](../scripts/desktop_graph.py) 传入明确的画布根。保留可见 `switch` 及描述，`unresolved` 中的 `item` 仅是本次 `items` 下标。对字面“甲 → 乙”提示只统计同范围内组名的匹配数。返回歧义、缺失、未验证、提示冲突或未知。即使两个名称各匹配一次，也不创建连线。用已核实版本的工作流数据核对端口、方向和组关系，不能凭距离、名称或排列猜测。详见[图源绑定](task-flow.md)。

## 像素输入前的只读检查

在 125% 显示缩放的独立测试中，未声明 DPI 感知的测试窗口把目标客户区点 (52, 50) 收成了 (41, 40)。已有像素操作入口会在派发前比对 [GetDpiForWindow](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-getdpiforwindow) 与 [GetScaleFactorForMonitor](https://learn.microsoft.com/en-us/windows/win32/api/shellscalingapi/nf-shellscalingapi-getscalefactorformonitor)，同时复核所在显示器。不一致或无法验证时停止。保护范围为 Python 入口的图案选择、点击和拖拽，不改变 DLL、进程 DPI 或系统设置。混合 DPI、窗口跨屏和调用期间动态缩放仍需单独验证。

## 原生接口范围

复用[随包 DLL 与构建记录](window-build.md)，ABI 7。[上游 C 头文件](https://github.com/vercel-labs/agent-desktop/blob/e00ed7ab4b53e5dbbe2a01600783b33ca97fbd29/crates/ffi/include/agent_desktop.h)定义结构。加载前核对 SHA-256，校验动作大小及所读结构的大小、对齐、字段偏移与版本。仅在创建线程操作和销毁适配器。显示器 v1 为 64 字节，精确窗口 v2 为 96 字节，精确界面 v2 为 48 字节。借用的指针只在列表存活期间读取。复制字段后在 `finally` 里调用匹配的释放函数，含出错路径。原生 JSON 独立释放，进程句柄用 `CloseHandle` 关闭。

已核对的 15 项均有 PE 导出。此处的调用只统计 Python 直接绑定对应符号的路径，不将同类操作计入。另有原有的 `ad_list_windows_exact` 已在同名窗口实测，新增 `ad_last_error_delivery_semantics` 在释放前读取当前线程的送达信息，错误分类和释放次序用模拟后端覆盖。

| 符号 | 直接绑定 | 调用 | 此阶段 Windows 实测 |
| --- | --- | --- | --- |
| `ad_list_displays` | 是 | 是 | 单主屏，负原点与混合缩放仅模拟 |
| `ad_list_surfaces_exact` | 是 | 是 | 同一进程两个测试窗口，不证明弹窗归属 |
| `ad_mouse_event` | 否 | 否 | 未验证 |
| `ad_mouse_event_with_modifiers` | 否 | 否 | 未验证 |
| `ad_mouse_wheel` | 否 | 否 | 未验证 |
| `ad_drag` | 否 | 否 | 未验证 |
| `ad_screenshot` | 否 | 否 | 未验证 |
| `ad_screenshot_window_exact` | 否 | 否 | 未验证 |
| `ad_launch_app_exact` | 否 | 否 | 未验证 |
| `ad_close_app` | 否 | 否 | 未验证 |
| `ad_list_apps` | 否 | 否 | 未验证 |
| `ad_get_clipboard` | 否 | 否 | 未验证 |
| `ad_set_clipboard` | 否 | 否 | 未验证 |
| `ad_find_exact` | 否 | 否 | 未验证 |
| `ad_execute_action_with_policy` | 否 | 否 | 未验证 |
