# Windows 任务、节点与批量编辑

适用于安装了完整技能的 Windows x64 环境。沿用随包 DLL 和 Python 标准库。下面的调用从本技能 `scripts` 目录导入。只有开头的只读代码适合直接检查。写入和前台授权示例必须对应用户当前任务。

## Electron 文本、保存与画布

### 首次编辑和短暂回滚

若窗口刚打开、编辑器可能尚未挂载，且已从对应文档核实原文，可显式等待。以下两种方式任选一种。已知编辑器可用时省略等待，直接按下节编辑。

```python
q = {"role":"textfield", "name":"Prompt", "within":{"name":"Shot 03"}}
# 单独等待，不请求写入
ready = win.wait_editor(q, expected_text, timeout_ms=6000)

# 或在同一任务的队列内等待。等待期间其他窗口可运行
jobs = task.queue()
jobs.wait_editor("mount", win, q, expected_text, timeout_ms=6000)
jobs.call("other", other_window, lambda w: w.read_plain(other_field))
observed = jobs.run()
```

- 显式等待适用于随包 DLL 支持的 Chromium 普通虚拟文本框。用完整快照检查出现和唯一性，仅在完整观察中还没有对应 ID 或名称时继续等待挂载。观察不完整、歧义、原文已变或原生拒绝均会停止。不要在 `POLICY_DENIED` 后改走等待来重试。出现后只局部取样，返回 `ready` 不包含文本或写入引用。
- 首次原生直接编辑会间隔至少 130 毫秒，核对两次实时身份和旧值。每个窗口只保留一份已就绪或刚验收的字段摘要。五秒内同一选择器、原文、运行时身份全部吻合才可免去额外的一次取样。当前写入的局部预检和原生锁内复核始终执行。切换任务、明确恢复或消费记录后重新判断。摘要不会传到另一个窗口。
- 若单项原生后台写入已经得到回执，并且在读到新值后又读到原文，仅配合 `SavedFile` 时可在保护下继续只读检查一次连续的原值区间。期限取剩余验证时间、保存时限和两秒中的最小值。期间保持写入互斥，绝不重发。重新读到新值后还要间隔至少 130 毫秒再确认，且保留完整文件核对和最终界面复查。看到新文件内容后再读到旧内容、文件不符、第三种文本、第二次回滚、控件替换、焦点冲突或到期都要停止。没有独立文件依据、普通引用写入、富文本和应用版本信号仍严格处理回退。
- `editor_mount_waits` 统计控件尚未出现的完整观察。首次稳定和复用次数见 `editor_ready`、`editor_warm`。旧值样本数及重新稳定次数见 `editor_old_samples`、`editor_restabilized`。耗时见 `editor_settle`、`editor_recheck`。结果未确认时检查 `delivery`、`cause` 和可选的 `editor_state`，核对文档后再决定下一步。恢复稳定本身不能证明已经保存。

### 一次写入多处修改

```python
from desktop_save import SavedFile, SavedRevision, replacements

# 先从目标窗口确认这是一个独立的普通文本叶子
q = {"role":"textfield", "name":"Prompt", "within":{"name":"Shot 03"}}
old = win.read_plain(q)
# 绝对路径和字段路径来自用户授权的本地项目，先核对窗口对应此文件
proof = SavedFile(project_path, ("shots", 2, "prompt"))
changes = [("冬季", "春季"), ("镜头03", "镜头04")]
preview = win.patch_text(q, old, changes, save=proof)
# 仅在已经审查原值、替换项和保存位置后，使用显式写入任务
receipt = win.patch_text(q, old, changes, mode="background", save=proof, timeout_ms=6500)
```

- `patch_text` 对同一份旧值做 1 至 64 处精确字面替换，旧片段必须各自唯一且区间不重叠。替换不级联，保留没动到的空白和换行，只发一次 `SetValue`。这会设置整个普通字段，不保证保留光标、选择范围或撤销历史。中文、表情与换行按原字符串核对。应用自动规范化文本时，先核对实际内容。
- 无自动化 ID 时要求名称在整窗唯一，可加 `within={"name":...}` 复核所属祖先，仍然检查全窗唯一性。已知 ID 的字段应提供精确 ID 和名称。不能把画布的节点标签直接当作可编辑控件。
- 结构化内容要先识别普通文本叶子。可用 `edit_segment(win, container, field, old, replacements(old, changes), mode="background")` 检查其他叶子、附件及顺序。第一次匹配后间隔至少 130 毫秒再观察一次。单体富文本、不明附件和图片占位符保持只读。这条路径只核对结构和文本。

### 应用保存确认

`win.replace_text` 和 `win.patch_text` 可指定 `save=`。保存确认适用于明确支持后台设置值的普通文本框，使用相同的原生交互锁、焦点检查和实时身份复核。符合下文条件的 Chromium 普通文本框配合 `SavedFile` 可复用当前整窗观察，缺少有效观察时先补查。`SavedRevision` 需要整窗的独立版本证据。省略 `save` 时，`verified` 只表示控件回读通过。指定证据时不发送快捷键、不点保存按钮、不直接写项目文件。若应用不自动保存，需要单独规划已授权的提交与验收步骤。

| 证据 | 要求与结果 |
| --- | --- |
| `SavedFile(text_path)` | 已有本地 UTF-8 纯文本文件，全文对应这个字段。先匹配旧文本，修改后要求全文等于预期。 |
| `SavedFile(project_path, ("shots", 2, "prompt"))` | 现有 UTF-8 严格 JSON 对象或数组，字符串键或从零开始的数组下标。指定叶子是字符串。预先构造目标文档，仅允许该叶子改变。格式缩进和对象键顺序可变。重复键、额外修改、错误路径或旧值不符会停止。 |
| `SavedRevision({"role":"status","id":"draft-revision"}, "Saved r3", "Saved r4", saving="Saving")` | 应用提供的独立、唯一、可见的文档保存版本，按名称核验。先确认旧版本，等待预期新版本，可指定过渡提示。结果为 `app_reported`，单独列出。不能把同一个常驻“已保存”图标、输入框、未变化的版本或任意计时器作为证据。 |

使用 `SavedFile(path, keys)` 验收 JSON 时，只允许指定路径上的字符串发生预期替换。完整文档摘要保留整数、小数、字符串、布尔值、空值、对象及有序数组的区别。小数直接按十进制精确解析，不经过二进制浮点转换。缩进、对象键顺序和小数末尾无意义的零不影响比较。重复键、非有限数值和无法可靠解析的内容不能作为成功证据。省略字段路径时按完整文本比较。

只使用调用方明确核实的文件和文档身份。文件上限 4 MiB，Windows 要求本地固定磁盘绝对路径，拒绝链接、重解析路径和特殊文件。应用原子替换文件时允许短暂缺失。已匹配后丢失、回滚或改变就暂停。文件结果 `saved` 代表观测时已从本地文件读取目标内容。不能据此确认写入来源、之后的回滚、云端同步或远端持久化。保存时会同步更新其他字段的应用优先使用有文档身份和版本的应用信号，或独立核对完整导出。

确认编辑器后开始独立保存等待。可用 `SavedFile(path, keys, timeout_ms=10000)` 或 `SavedRevision(..., timeout_ms=10000)` 单独设置保存期限，省略时沿用编辑的 `timeout_ms`。预检、编辑器验证与保存确认分别计时。底层同步调用无法抢占。保存证据初次匹配后，间隔至少 130 毫秒再次核验，重查窗口、进程、编辑器运行时身份和当前值，最后再查保存证据。保存未确认时 `save_unconfirmed` 携带 `editor_verified`、`cause` 与 `recheck_before_retry`。先检查应用及文件，不重发。计时和计数见 `save_wait`、`save_polls`、`save_confirmed`、`save_pending`。后台动作的 `background_success` 仍只统计界面确认。

队列每次只执行一次调度，派发、等待、保存轮询或回调返回后，即使尚未完成也重新选择任务。优先处理已到轮询时刻的保存确认，再按期限处理其他就绪项。同一窗口始终按入队顺序执行。等待期间其他窗口可以正常运行，队列不能抢占已开始的同步调用。确认超时立即暂停，后续队列步骤不再派发。检查 `TaskError.info["unconfirmed_saves"]` 中所有尚未确认的保存项，禁止自动重发。文件仍是旧内容时，等待间隔从 12 毫秒增至最多 40 毫秒，版本控件最多 160 毫秒。只有上次完整读取为旧内容、文件标识未变且剩余时间大于 180 毫秒，才可在 200 毫秒的检查间隔内跳过重复读文件。首次匹配后继续按内容取样，最终复查也必须重读。统计见 `save_reads`、`save_reads_skipped` 和 `queue_sleeps`。

```python
jobs = task.queue()
jobs.edit_saved("A-save", win, q, old, replacements(old, changes), proof, timeout_ms=6500)
jobs.call("A-next", win, lambda w: w.read_plain(q))
jobs.call("B-read", other_window, lambda w: w.read_plain(other_field))
results = jobs.run()
```

同一窗口只有上一项完成后才能继续。其他窗口在等待保存期间可以前进，前提是它们的任务互不依赖、不会共同修改同一文档。写入仍串行。另一窗口中止时，错误中的 `unconfirmed_saves` 列出待核实的任务名。队列不会自动重试，队列内存状态不跨进程恢复。不要把普通批次的编辑成功记录作为持久化证明。

### 自动建立只读画布索引

```python
from desktop_graph import Graph, semantic_index

# 先确认图源属于当前画布和版本。也可传入仅含一个 Mermaid 围栏的 Markdown 或工作流字典。
graph = Graph.parse("""flowchart LR
subgraph Shot_1
A[Source] --> B[Render]
end
B --> C[Preview]""")
view = win.inspect(depth=42)
board = semantic_index(view, source=graph)
root = board["root"]
# 已确认画布根但没有可靠图源时，只列界面内容
visible = semantic_index(view, root)
# 只有已核实刷新范围、画布锚点能重新解析时才用局部复查
updated = graph.observe(win.refresh(root, depth=10), root)
```

- 从一次完整观察按可见标签及其出现次数寻找有名称或 ID 的容器。同一组标签的嵌套容器只算一个画布。存在多块匹配的画布时停止，核实后显式传入 `root`。无图源时必须指定根，结果为 `items`、`counts` 和 `topology="unavailable"`，仅报告可见角色、名称、ID、位置、选中状态和所属容器。不会读取编辑器值作为标签，也不会推断连线。匿名容器边界不可靠时可为 `None`。
- 支持受限的 Mermaid `flowchart` 或 `graph`，方向 LR、RL、TB、TD、BT。每行只写一种声明或有向链。用英文字母、数字和下划线命名 ID，首字符不能为数字。节点首次出现需写 `ID[标签]`，后续可引用 ID。分组用 `subgraph 标识` 和 `end`。不运行脚本或指令，遇到未支持的语法停止。
- 也可用 `Graph.workflow(data)` 传入显式结构。每个 `nodes` 成员需有 `id` 和 `data.label`，可用 `type="group"`、`parentId`。每个 `edges` 成员需有 `source` 和 `target`，可用 `sourceHandle`、`targetHandle` 表示端口。只解析这些字段。复杂素材用途继续用下文的 `canvas_index` 和已核实的后代标记。
- 默认核对唯一画布下全部 `statictext` 标签，包括分组。需要时用 `labels` 明确标签角色和范围。同名标签只在图源 ID 能和界面 ID 唯一对应时自动消歧。否则为每项提供 `pins={"a":{"id":"text-a"},"b":{"within":{"id":"node-b"}}}` 等额外证据。匹配要求无缺失、无额外标签且一一对应。部分观察、裁剪、隐藏、受保护、重名无法区分时停止。
- `topology="document"` 的分组、端口和入出边来自图源。界面独立核对标签与屏幕位置。标签完全相同但连线不同的两个版本，仅凭标签无法区分，须核对文档版本。结果的 `label_bounds` 只覆盖文字，不能当作整块节点边界或点击坐标。不会据此生成、发布、替换素材或拖动节点。

## 先用一次观察定位

```python
from desktop_task import DesktopTask, TaskError

with DesktopTask() as task:
    windows = task.windows(app)
    # 使用已核实的窗口 ID、应用 EXE 名、PID。多文档应用建议传入已核实的标题。
    win = task.window(window_id, app, pid, title=title, depth=16)
    q = {"role": "textfield", "name": "Name", "within": {"name": "Group 01"}}
    view = win.inspect()
    candidates = win.locate(view, q, fields=["id", "role", "path", "bounds"], limit=4)
    if not candidates["count"] or candidates["partial"]:
        candidates = win.explore(q, depths=(4, 8, 16, 32), timeout_ms=8000)
    print(candidates)
print(task.metrics())
```

- 一次任务只建立一个 `DesktopTask`。在同一线程复用，结束时释放。多个窗口各用自己的 `Window`。观察结果仅供查询，写入不接受持久化的控件引用。进程实例、线程、窗口与文档不符时停止。若文档切换不会改标题，还要用应用提供的文档标识确认。
- 只读 `inspect` 对应 `ad_gs_inspect_window_v1`，保留原始层级和屏幕边界。深度 1 至 64，观察超时 1 至 60,000 毫秒。深度限制可能遗漏更深的项目。浅层唯一只说明当前观察内唯一。进入写入流程前选足够的深度。对标记为不完整的观察不写。
- 选择器按字段同时满足匹配。`role`、`name`（允许空字符串）、`id`、`id_kind`、`value` 和 `group` 采用精确匹配。自动化 ID 可能复用或随排序变化。`path` 是从根到直接父节点的名称列表。`parent` 仅匹配直接父节点，`within` 匹配任意祖先，`has` 匹配至少一个后代。向上找可操作父节点可用 `{"role":"button","has":{"name":"Shot 01"}}`。
- `states` 和 `actions` 要求控件包含全部指定项。还可用 `visible`、`focused`、`selected`、`expanded`、`editable`。可见依据提供方状态，不判断其他程序遮挡。焦点与可编辑状态是进入编辑的线索，仍应验证实际文本框和当前值。
- `bounds` 精确匹配屏幕矩形。`region` 要求控件完全落入指定屏幕矩形。`relative` 按父矩形的比例限定区域。三者均按左、上、宽、高排列。候选不唯一时检查 `count`、`items` 和 `differences`。不要选第一项碰运气。
- [只读查询与能力判断](read-only.md)说明 `page`、`iter_query`、缺失字段和快照引用的有效期。遇到 `switch` 只列候选及 `unresolved` 原因。先核实图源，再判断端口与方向。
- `view.query(q)` 可多次使用。默认限制输出并省略值。额外字段投影在 Python 侧完成，不能减少该次原生遍历。需要刷新一个已确认的根时使用 `win.inspect(subtree={"id":"group-01"})`。根须有上一份整窗观察分配的合格引用。上游在无法直接解析根时会读整窗再裁剪。用 `a.diff(b, q)` 比较同一范围和深度的观察。唯一 ID 优先，其他项按位置呈现，位置差异仅供排查。
- 用 `task.wait_window(app,pid=pid,title=title)` 等待窗口。用 `win.wait(q,lambda n: n["focused"] and n["editable"],timeout_ms=2500)` 等待状态。每次重新读取，条件满足即返回。等待保存时匹配应用的已保存标志，不能用输入成功推断。超时针对观察或验证阶段，原生派发仍有自己的超时与交互锁。

## 多窗口、局部观察与原生批处理

`DesktopTask` 在同一任务内按窗口身份、深度和标题管理窗口。同一 HWND 的不同视图在队列里共用一条先进先出队列。换文档或窗口重建后重新核实，避免用旧任务继续写。一个任务只在创建它的线程调用 DLL。

### 等待 A 时处理 B

```python
from desktop_task import DesktopTask
from desktop_series import CheckboxPanel, FieldPanel, native_renames

with DesktopTask(write=True) as task:
    a = task.window(id_a, app_a, pid_a, title=title_a)
    b = task.window(id_b, app_b, pid_b, title=title_b)
    jobs = task.queue()
    jobs.wait("saved", a, {"id":"save-status"}, lambda n: n["name"] == "Saved",
              timeout_ms=30000)
    jobs.call("verify", a, lambda w: w.read_text({"id":"name-01"}))
    # 只在已授权变更该纯文本框且核实旧值后安排写入
    jobs.call("edit", b, lambda w: w.replace_text(field, old, new, mode="background"))
    report = jobs.run()
```

- 每个窗口每轮最多一次观察或一次同步调用。等待未满足时让其他窗口先行，同一窗口后续步骤必须等前项结束。只有所有窗口都无事可做时才休眠。长流程按独立检查点拆小，避免一个大批次阻塞所有窗口。
- `wait`、`wait_panel`、`wait_editor` 的超时从等待成为队首起计算。启动 `run()` 时各窗口已有的队首同时开始计时，后继等待从同窗口前一项完成时开始。窗口核验、其他窗口的同步操作、保存轮询和重新调度都占用这段时间。正在执行的 DLL 调用无法抢占，返回时可能已经超时。迟到的结果不能放行后续写入。保存与等待同时到期时优先处理保存确认。
- 回调使用可信代码并通过传入窗口的受保护接口执行。不要自行切前台、绕过操作锁或重新进入队列。队列只能运行一次。遇异常停止后续任务。查看 `TaskError.info` 中的 `step` 和 `completed`，先查已送达的效果，禁止重放整个队列。
- 通过 `jobs.call` 运行内置 `batch(..., apply=True)` 时直接返回原始结果，勿丢弃或转换成普通字典。只有整批执行完毕且通过最终验收后才继续后续步骤。普通回调返回的业务字典不会被当作批处理控制信号。回调本身是一个同步步骤，每次只做一项独立任务。
- 任务写入、画布移动、前台动作和激活共用进程内锁及 Windows 登录会话内命名互斥量，争用时拒绝。验证期间也持锁。前台激活和实际操作各自检查授权和身份，后续动作仍要求目标确实处于前台。旧版本、外部应用及直接调用底层适配器不受这个任务锁管理，原生交互锁和前台保护继续有效。用户输入冲突仍会暂停，不抢回窗口。

### 选择读取方式

| 需求 | 调用方式 | 边界 |
| --- | --- | --- |
| 同一画面多次定位 | `view = win.inspect()` 后反复 `view.one(q)` 或 `win.locate(view, q)` | ID、角色索引保留所有候选。每个观察最多缓存 128 个选择器。新观察重新建索引。只从当前观察取值，不能据此推断界面没有变化。 |
| 需要局部结构 | `win.refresh({"id":"group-01"}, depth=6)` | 复用最多 64 个根引用，核对窗口归属、类型、名称和 ID。根缺失或暂不可用时允许一次只读重定位。承担整窗回退成本的提供方未必更快。 |
| 反复查看少量文本 | `p = FieldPanel(win, [field])` 后 `p.read()` | 1 至 16 个后台可见独立文本框，须有唯一自动化 ID 和精确名称，可加一个具名祖先。首次直接通过 UIA 唯一查询，`p.initial` 为初次值映射。以后 `p.read()` 取新值。核对父链、运行时身份、进程、标题和密码属性。没有可写引用。 |
| 反复核对明确的复选框 | `p = CheckboxPanel.locate(win, selectors)` 后 `p.read()` | 1 至 32 个标准 Win32 自动二态复选框。只给出 `role="checkbox"`、十进制 ID 和完整名称时直接核对唯一 UIA 控件、子窗口和原生状态。复杂选择器仍使用完整观察与矩形匹配。按选择器顺序返回布尔值元组。需要更多信息时用 `p.describe()` 检查最近一次观察。 |

等待局部值可调用 `jobs.wait_panel("done", p, predicate, timeout_ms=5000)`。每轮重新读，谓词接收 `p.read()` 的结果。不要把有副作用的操作放进谓词。只在上述范围内使用局部读取。遇到遮挡、重排、权限不足、密码、控件重建、同 ID 冲突或无法确认读取范围时停止，改用整窗只读检查。单次采集期间被外部改动的界面无法提供事务一致性。

### 首次定位与写后验证

```python
# 使用经过核实的窗口和字段身份。此例前两行只读。
q = {"role":"textfield", "name":"Name", "id":"name-01", "within":{"name":"Group 01"}}
initial = win.read_plain(q)
# 仅当用户已授权修改，且初值符合任务期望时执行。
if initial == expected:
    result = win.replace_text(q, expected, desired, mode="background")
```

- 只读入口按 ID 核实整窗唯一性，再检查精确名称、可选具名祖先、父链和进程归属。无 ID 时 `q = {"role":"textfield","name":label}` 要求控件自身确实没有 ID 且完整非空名称在整窗唯一。拒绝密码、只读、禁用、不可见、包含子控件或对象替换符的编辑器。只用于已知普通文本。查不到、重名、标题或控件身份变化时，重新做整窗只读检查。
- 单项写入始终核对唯一目标、旧值和原生交互保护。后台 `replace_text` 的精确角色、ID、名称及可选具名祖先选择器默认使用局部复核。无 ID 的唯一名称支持可选的具名祖先，直接替换须显式传 `local=True`。使用 `save` 时会自动启用局部复核。`local=False` 或调用方自定义验证使用通用完整观察。只有不带自定义结果验证的后台纯文本动作能选择局部复核。
- 随包 DLL 对 UIA 框架为 Chrome、无独立 HWND、可键盘聚焦的普通虚拟编辑器支持单项直接写入。先核对整窗可见范围及目标唯一性，保留局部旧值和运行时身份核验，在原生交互锁内重新定位并核对后只发送一次。不缓存可写对象。整窗唯一性查询仍可能遍历控件树。其他合格的后台字段沿用完整观察与引用解析。自定义预检、结果验证、前台输入、依赖界面版本的保存和原生整批操作沿用各自的保护流程。派发后结果不确定绝不切换入口。
- 观察 `coverage_reused`、`direct_edits`、`full_snapshots`、`direct_readbacks`、`edit_preflight` 和 `to_edit_gate`。最后一项从直接编辑开始计至原生发送前回调，包含局部预检和锁内定位，发送前仍有现场检查。原生值严格匹配可作为第一次读数，独立稳定复核仍必需。
- 首次读数可以来自原生 `delivered_verified` 且范围是 `element_value`、值严格相等的动作回执。其余情况重新查询，允许在首次匹配前读到旧值。每次都重新按窗口、唯一性、父链运行时标识和值独立核验，第一次匹配后至少等 130 毫秒才发起最终查询，避免把查询本身的耗时算入稳定观察。局部写入验证的超时须大于 130 毫秒，并预留查询时间。除前文限定的原生单项原值复查外，出现回滚、意外值、目标替换或超时时暂停并检查状态。只轮询读取，禁止补发。此检查只代表采样时的控件状态，自动保存、素材关联或持久化须独立验证。
- `task.metrics()` 的 `receipt_reads`、`field_reads` 分别统计单项回执采信和局部读取。原生批次的 `native_receipt_reads`、`native_field_reads`（字段数）、`native_field_queries`（局部查询次数）、`native_snapshots`（整窗观察次数） 单独统计。批次内耗时可看 `native_preflight`、`native_dispatch` 和 `native_verify`。它们已计入批次总时间，原生派发本身包含焦点监测和原生回读。

单项直接编辑、带文件保存的写入、原生批量改名和复选框批次均自行核对虚拟化范围。当前窗口的整窗观察须完整、深度足够、代次有效。后台复用还要求目标当时在后台，前台窗口和最后输入时间与观察时一致。复用时 `coverage_reused` 计一次。只有子树、已有写入、其他别名更新观察或输入环境改变时，写入入口自行补查整窗。原生批次在获取写入锁后复核同一份证据，发生冲突则在派发前暂停。局部字段读取不获取整窗，恢复未决步骤始终读取新状态。整窗只能反映提供方暴露的内容，应用未声明的虚拟化仍须由使用方识别。

虚拟列表仅对有独立业务证据的后台普通文本框开放单项写入。使用 `panel = FieldPanel(win, [q], record_identity=read_current_record)`，再把 `field_panel=panel` 传给 `win.capability` 和 `win.perform`。两处均要求同一窗口、精确的 `role="textfield"`、`id`、`name`、可选具名祖先和明确的旧值、新值与 `plain=True`。

- `read_current_record()` 必须从可信的独立应用数据源只读获取当前编辑槽实际绑定的 `(文档ID, 记录ID)`。两个值均为非空字符串，面板内各字段须属于同一记录。创建面板时先确认当前记录正是授权目标。不要返回常量、预期值、UIA 运行时 ID、行号或缓存。无法取得此证据就保持只读。
- 面板创建时固定该身份，读取、预检、回调后派发前及写后稳定回读均复核。控件与祖先的运行时身份还要分别核对。缺少业务身份会拒绝虚拟行写入，绑定发生变化会停止。没有独立证据的面板仍能只读使用。批处理不能借用面板授权虚拟行。

### 经授权的后台批处理

```python
# 已确认同一窗口内两个独立的标准自动二态框
panel = CheckboxPanel.locate(win, [
    {"role":"checkbox","id":"107","name":"Preview"},
    {"role":"checkbox","id":"108","name":"Guides"},
])
preview = panel.set([True, False], check_file)
# 人工或任务上下文确认目标和预期，原值变动需重新审查
receipt = panel.set([True, False], check_file, apply=True)

# 独立纯文本框，按实际应用的 ID、名称、父节点和预期旧值配置
entries = [({"id":"name-01","name":"Name","within":{"name":"Group 01"}}, old, new)]
preview = native_renames(win, entries, text_file)
receipt = native_renames(win, entries, text_file, apply=True)
```

- 独立编辑用原生入口，每批 1 至 32 项，后台专用，默认预检。复选框在一次交互锁和完整前台监测范围内逐项验证与通知。每个动作都检查线程焦点和子窗口状态，结束后重新读取整组。手动、三态和自绘控件用各自的已有入口。
- 纯文本入口要求每项唯一自动化 ID、名称、明确旧值和新值。仅用于已确认的独立普通文本框。核对全组后按顺序通过原版引用动作执行，每项保留交互锁与前台保护。每项先查实时旧值，原版在交互锁内严格重新解析完整引用，写完独立复核当前字段，最后验收全组。验收当前字段时，同一次 UIA 查询可读取下一项的初值。按 ID 匹配全部候选，不使用返回顺序。新计划完整成功时只取首尾两次整窗观察，另行预览和断点复核另计。不能替代应用的条件写入或自动保存确认。需要依赖、等待、临时编辑器或富文本时继续用下文的通用流程。
- 每份计划使用独立检查点。每次写入前同步记录待确认，成功后记为完成。出现中断、校验失败或部分完成时先核对应用，恢复按原计划读取已执行结果。保留检查点，不自动撤回或直接重发。不支持零散切换多个窗口组成一个原子事务。
- 用 `view.cache_info()` 检查缓存命中和遍历次数。用 `task.metrics()` 查看整窗、局部、等待和原生批次统计。原生整批耗时包含内部观察、派发和检查点开销，分项读数不可直接相加。

## 读写与授权

```python
from desktop_flow import batch, edit_segment, renames

with DesktopTask(write=True) as task:
    win = task.window(window_id, app, pid, title=title)
    field = {"id":"name-01", "role":"textfield", "within":{"name":"Group 01"}}
    old = win.read_text(field)
    preview = win.replace_text(field, old, new_name)  # 预检
    # 仅在已核实这是纯文本叶子、原值和目标值均正确时执行
    result = win.replace_text(field, old, new_name, mode="background")
```

`write=True` 仅允许该任务请求写入。默认模式为 `read`。优先使用 `background`，不自动降级或提升。每次写入前重新唯一匹配并验证归属。常规引用操作重取完整观察，符合上述条件的单项后台编辑直接在原生锁内复核。纯文本替换只接受已知旧值，按值回读，不借助剪贴板。节点或分组名称若是独立文本框，沿用相同入口。临时编辑器应先核实进入编辑的动作，等待目标出现，再替换并验证提交后的外层名称。

| 操作 | 参数与限制 |
| --- | --- |
| 原生选择 | `win.perform(q,"select",value="Review",mode="background")`。用已公开选项名和当前值或选中状态验证。后台不尝试打开已声明折叠弹出菜单的控件。 |
| 受控操作 | `click`、`check`、`uncheck`、`expand`、`collapse`、`scroll_to`。能力和送达受上游及 Windows 提供方限制。 |
| 右键、双击和滚动 | 后台 `right_click`、`scroll` 按控件能力及策略判断。滚动示例为 `value=["down",2]`。后台双击不支持。前台指针操作的限制见下文。 |
| 焦点及组合键 | `focus`、`key` 仅限已授权前台。按键只针对已聚焦的唯一目标，例如 `value="ctrl+a"`。禁止借助系统切换快捷键绕过范围。 |
| 拖拽 | 在同一任务中通过 `task.native` 调用 [单样本画布接口](../SKILL.md)。仅在已授权的写入任务、无暂停状态时获取底层适配器。不要把它当作前台授权。 |

点击、右键、双击、滚动、按键等操作必须提供 `verify`，回调接收重新读取的节点并返回布尔值。动作后应观察另一个节点时传入 `observe` 选择器。不要用始终为真的回调。无法取得独立结果时保留只读。

### 回调和断点

可复用的编辑槽不能证明当前业务记录。指定 FieldPanel 时，回调后先核对独立记录标识，在整窗、字段和文档复查结束后再次读取。标识不同或无法取得时在派发前停止。记录读取器必须只读并读取应用当前记录，不能返回缓存值。

`before_send` 和批处理写入 `pending` 都可能让界面发生变化。跨越这类回调的写入共享原有时限。回调前后必须确认同一个控件和祖先，随后只使用新快照里的引用。整窗验收和局部验收都要复核普通文本条件与预期旧值。不要在回调中改变编辑对象。

- 对可独立定位的普通编辑器，随包 DLL 核实字段和祖先并精确读取当前值。其他引用动作在绑定窗口内以唯一的自动化编号或无编号时的唯一名称定位，再逐层比较 Windows UI Automation 运行时标识。名称和位置相同无法证明实例相同。虚拟行仍需独立业务身份。
- 无法核实、发生变化或派发前超时时，检查 `dispatch_started=False` 与 `delivery=not_sent`。批处理仅撤回本次已证明未发出的预留。写回失败或进入派发后无法证明送达时保留未决保护，先独立核实，禁止重放。
- 原生提供方可能阻塞至超过剩余时限。返回后会检查预算，不能通过重置时钟继续发送。系统核验和实际调用无法原子化，也无法追溯两次观察之间完全恢复的状态。

只有在明确知道后台不支持、之前没有未确认送达、用户已授权前台交互的条件下，才在当前 `with` 内登记授权。根据授权原文选择最小范围。

```python
task.allow_foreground(win, actions=["activate", "focus"], scope="window", authorized=True)
active = win.activate(timeout_ms=3000)
receipt = active.activation  # 仅当调用成功才执行下一步
win.perform(field, "focus", mode="foreground")
```

`window` 限当前窗口和可选标题，`app` 限本次同一个应用进程，`task` 限当前任务。授权只覆盖列出的动作，退出任务后失效。未单独授权 `activate` 时不可主动切换窗口。前台动作可能移动指针、改变焦点。代码检查窗口、目标线程和前台，前台模式还观察最后输入时间，不记录键值。检测冲突后停止后续步骤。轮询可能漏掉瞬时变化，已进入系统的同步调用无法撤回。系统可能把程序自己的合成输入也计入最后输入时间，此时同样暂停。普通暂停只在独立核对后调用 `task.resume(inspected=True)`。不尝试抢回焦点。禁止在未确认结果时换入口重发。

### 动作回执与暂停恢复

需要确认一次操作的界面变化时，在原来的 `win.perform` 上加 `expect`。下例假设已独立核准窗口实例和非空文档标题，任务允许写入，且用户已授权当前窗口的前台按键。焦点必须已在唯一的搜索框。示例中的 ID 应换成当前应用实际公开的稳定 ID。

```python
from desktop_task import TaskError

try:
    result = win.perform(
        {"id": "search", "role": "textfield"}, "key", value="enter", mode="foreground",
        observe={"id": "result-14", "role": "group"}, expect={"selected": True},
        timeout_ms=3000,
    )
except TaskError as error:
    # 保留原始错误并停止依赖步骤。不要在异常处理中重发或恢复。
    receipt = error.info.get("receipt")
    raise
else:
    receipt = result["receipt"]
```

| 要核实的效果 | 原动作与附加条件 |
|---|---|
| 按键或点击后的新结果 | `key` 或 `click` 配合 `observe`。只查同一窗口。要求新控件显现可用 `expect={"visible": True}`，已经可见时拒绝发送。 |
| 展开、勾选或聚焦 | 对原控件分别用 `expand` 与 `{"expanded": True}`、`check` 与 `{"states": ["checked"]}`、`focus` 与 `{"focused": True}`。已满足主条件时不操作。 |
| 清空普通输入框 | `win.perform(field, "set_value", mode="background", plain=True, expected=old, value="", expect={"value": ""})`。只有精确读到 `""` 才算清空，空格会原样保留。 |

- 此入口要求操作和验收选择器各有精确的 `id`、`role`，可加 `name`。省略 `observe` 就核对原控件。仅按键和点击可另选目标。可合并上表中的正向状态和字符串值，必须同一完整观察内全部满足。预先检查是否已满足，避免把原有结果归给新动作。普通文本旧值已等于新值且其余条件也已满足时沿用 `already / not_sent`。
- 这是单项声明式核对。不能混用回调、局部字段选项、虚拟面板或保存证明，也不在有待确认保存时启动。既有 `verify`、批处理及保存流程继续使用原接口。复核不调用操作方的回调。对已知只露出局部行的窗口、受保护或不唯一的目标，不用相同 ID 推断业务身份。
- 整次操作共用一个高精度单调期限，涵盖预检、单次派发、读取和自动复核。需要至少两次不同的新整窗观察，首次命中后满 130 毫秒再取样，期间观测到回滚就停止。派发前若连稳定确认所需的时间都没有，直接报 `timeout / not_sent`。原生同步调用可能晚归，迟到结果不能按期成功。
- 发送时出现输入时间变化或丢失原生回执等情况，若尚未取到后置样本、仍有时间且身份和监测条件允许，会自动只读核对一次，期间可以分次取样。观察到前台切换、目标线程变化或监测失败会停止，不追随新焦点。复核也监测新输入并清除临时观察。系统可能把自身动作计入最后输入时间，此时 `input_source="unknown"`。即使预期结果已出现，仍然保留原错误和暂停。

**普通文本框的清空入口**

先用独立方式核对窗口、文档和当前纯文本。选择器需要唯一的控件 ID 和角色，可带名称。请勿将原文持久化到日志或追踪记录。预检可显式选择只读模式，预检结果不授予写入权限。

```python
def preview_clear(win, field, old):
    request = dict(where=field, verb="clear", expected=old, plain=True, mode="read")
    return win.capabilities([request])


def clear_authorized_field(win, field, old):
    return win.clear(field, plain=True, expected=old, mode="background")
```

- `win.clear(field, plain=True, expected=old)` 默认只读。执行需要明确的后台写任务。也可用 `win.perform(field, "clear", plain=True, expected=old, mode="background")`。单项和批量入口都核对原值及可编辑性。若所选字段缩小了范围，而另一个角色的控件也使用同一 ID，仍然拒绝。
- Windows 上游 1.4.1 的 [clear_steps](https://github.com/vercel-labs/agent-desktop/blob/e00ed7ab4b53e5dbbe2a01600783b33ca97fbd29/crates/windows/src/actions/value_write.rs) 最终用空字符串调用写值操作。这里复用已有 `set_value` 和原生回执协议，回执中的 `verb` 仍是 `set_value`，不改变 DLL、构建或许可。只发一次，按原预算至少两次独立稳定读回。不会通过剪贴板、模拟按键、切前台或自动重试补救。
- 绑定局部读值时先完成窗口清单核对，再独立读取原字段和父链证明，按原窗口句柄直接确认文档标题。末次读值到派发之间不再枚举窗口，缺少证据、旧值变化或发生接管就拒绝。应用仍可能在独立读取和写入之间自行更新。
- 已准确观察到空字符串时返回 `already / not_sent`。旧值缺失时拒绝，不根据缺失推断空串。无法绑定标题、仅见虚拟列表的一部分、含附加对象、受保护或不可编辑时停止。清空不接受替换值、回调和自定义验收。需要局部编辑、业务身份或保存验证时使用相应专用入口。送达未知必须保持暂停，明确交还控制权也不能代替缺失的送达证据。
- 本次仅交付 Python 普通文本入口。未验收通用富文本、嵌入对象、前台清空、CLI 或 MCP。

**清空后的精确读回**

上游整窗快照会省略空字符串。整窗里的 `value` 缺失或为 `None` 时，单凭快照无法确认清空。不要把未读到的旧值当成 `""` 传给 `expected`。

- 对支持局部读取、具有唯一 AutomationId 的后台普通 `textfield`，派发前先核对整窗可读旧值与 UIA 局部读数，并绑定该控件和父链的运行时身份证据。允许选择器省略名称，实际名称从整窗观察取得。无需设置 `local=True`，不会切换写入通道。
- 每个有效的整窗样本都要重新确认原窗口、进程实例、线程、文档、唯一目标和可编辑普通叶子。已绑定局部证据时，再只读查询同一字段。整窗有字符串时两者必须一致，缺少字符串时必须由该次局部读取精确确认空串。其他声明条件仍由同一次整窗观察证明。补读不改写快照，也不会把未绑定的新控件当作原目标。
- 清空前先绑定原文与控件，复查文档后再独立读取。已绑定局部读数时，第二次的控件、父链和完整原文必须仍然一致。原先只能读整窗时，重新核实完整观察、唯一目标、父链与原文，不能临时改用另一读数。变化、证据不足或剩余时限不足时不发送。
- 声明式清空也监测最后输入时间。补读计入本次期限，首次完整命中后至少间隔 130 毫秒再取新样本。证据不足、读取失败、冲突或回滚都不能放行。自动复核、`reconcile()` 和 `resume_verified()` 复用派发前的身份约束，每次重新取证。即使文本已空，送达未知仍保持暂停。接管后须独立核实并明确交还，原身份已失效时不能解锁。不要重发清空或按键。

**看回执。** 新入口成功看 `result["receipt"]`，出错看 `TaskError.info["receipt"]`。旧调用成功返回格式不变。任务的 `last_receipt()` 返回上次非只读 `perform` 结束时的副本，后来的被拒请求也有自己的回执。暂停时用 `inspect_interruption()` 找到实际阻断的动作，无此动作时返回 `None`。两者均不读取窗口，均不代表新的写入许可。

| 字段 | 用法 |
|---|---|
| `action_id`、`sequence`、`instance`、窗口、进程、线程 | 同一任务内关联原动作。只用原任务返回的 ID。回执省略按键正文、文本值、标题和选择器。 |
| `verb`、`order`、`stage`、`conflict_reason` | 对声明式动作记录适配器调用和监测发现的先后。不能据此推断物理输入来源或系统完整事件序列。 |
| `dispatch_started`、`delivery`、`code`、`cause` | 进入适配器调用后仍可能被原生层跳过。先看送达证据，再看独立回读。界面复核不改写原送达结论。 |
| `effect`、`samples`、`review`、`review_error`、`review_conflict` | 核对界面条件、累计后置样本数、自动或显式复核与本次复核失败原因。界面已达成也可能是用户操作的结果。业务完成和持久化另查。 |
| `requires_inspection`、`can_continue`、`next_step`、`retired` | 决定是否停止核对原实例。任何回执都不授权重放，`retry_safe` 始终为假。 |

**如何看原生动作的送达证据。** `perform` 按原生动作名、`disposition` 和实际执行步骤核对回执。仅有调用成功、诊断信息、动作不符或证据矛盾时按 `unknown` 暂停。收到匹配送达证据后若发生中断，记为 `acknowledged`。正常送达且通过独立验收才记为 `confirmed`。界面已满足与本次动作是否送达分开记录，`business`、`persistence` 仍为 `not_checked`。

预检就已满足时 `dispatch_started=False`。若进入 DLL 后才收到 `not_delivered`、已核实的 `AlreadyInState / skipped` 及匹配的目标状态，`dispatch_started=True`，`delivery="not_sent"`。回读满足后 `effect="already"`，`can_continue=False`。此时先停下核对外部变化，禁止补发。没有其他中断时，独立核实后可显式解除普通暂停。批处理保留已核实步骤的完成标记，写入次数不增加，后续步骤停止。若还发生了声明式动作中断，缺少送达确认，不能用 `resume_verified` 解锁。

**中断后按以下顺序处理。**

读取失败与交互冲突可以同时出现。例如复核快照超时，同时检测到新输入，回执会同时保留 `review_error="timeout"` 和 `review_conflict="input_changed"`。原动作已有的 `conflict_reason` 与 `stage` 保持不变。

核对当前中断动作时查看 `retired`。枚举、重新附加、验证、读取快照或复核期间，一旦确认目标消失、进程实例、线程、绑定文档或快照归属改变，相关旧观察和引用失效，动作永久标记为 `retired=True`、`effect="unverified"`。编号或标题恢复、重新绑定窗口都无法恢复这个动作。其他窗口的变化、临时读取失败或证据缺失本身不会废止原目标，但复核未通过时仍须保持暂停。

声明式清空已绑定控件和父链身份时，同一任务的 `read_plain()`、`FieldPanel` 初始化和读取、自动或显式复核都核对原窗口实例与唯一 AutomationId。不同观察深度或窗口别名也适用。读到不同的运行时身份后，任务立即废止该动作，清除该窗口所有别名的旧观察、引用、游标和编辑器缓存。即使换回原控件，旧 `action_id` 也不能重新核验或解除暂停。先独立核实原文档与实际结果，禁止重发。

只读接口保留各自的语义。`read_plain()` 仍可返回当前字段值，`FieldPanel.read()` 仍会在面板身份改变时报告 `window_changed`。面板中的其他字段变化不会废止原动作。不要仅凭面板错误或读到空串判断能否继续，应查看 `task.inspect_interruption()`。

1. 停止所有窗口的后续写入。查看 `row = task.inspect_interruption()`。仍是该任务、该窗口和该目标时，可按需调用 `task.reconcile(row["action_id"], timeout_ms=3000)` 重新只读核对。显式请求有自己的时限，不续期原动作，不解锁任务。
2. 只有声明了效果且已经进入发送、收到原生确认的可恢复动作，在独立核实原文档和实际效果、用户明确交还控制权后，才调用 `task.resume_verified(row["action_id"], inspected=True, control_returned=True)`。它会重新核对身份、权限、前台、输入和稳定效果。成功只解除暂停，原队列不会重启。按已完成步骤选择下一项。
3. 送达未知、已失去身份、未决断点、保存尚未确认或再次发生接管时保持停止。不能仅凭界面相同、旧回执、换窗口或 `resume(inspected=True)` 清除此类动作的保护。已退役的身份、没有可靠送达证据的动作需要另行人工核对原应用，禁止用新任务重放。任务退出即丢弃内存中的验收条件，此功能不跨重启。

### 激活回执与冲突

`activate` 需单独授权。已在前台时不发送激活请求。其他情况最多请求一次，之后只读轮询，单次期限包括身份检查和最终整窗观察。超时范围为 1–60000 毫秒。同步系统调用可能晚返回，逾期结果不能放行。激活只确认目标窗口，键入前仍要核对控件焦点。

成功返回的 `View` 附带 `activation`。请求开始后若失败，从 `TaskError.info["activation"]` 读取回执。查看 `requested` 是否进入激活调用、`reported` 系统返回值（无返回时为 None）、`observed` 是否观察到目标在前台、`polls` 请求后的采样次数及 `delivery`。

| status | 含义 |
| --- | --- |
| `already_foreground` | 原来就在前台。无请求，送达为 `not_sent`。 |
| `confirmed`、`delayed` | 系统报告成功，第一次或稍后才观测到目标，最终身份和窗口观察也通过。 |
| `rejected` | 系统报告失败，期限内未确认目标获得前台。 |
| `unconfirmed` | 未完成核验，例如结果矛盾、超时、接管或窗口变化。 |

失败后检查送达和暂停状态。已经进入激活调用就不能以失败推断未发送，即使下一次恰好看到目标在前台也不要自动继续。先只读核对原窗口、文档、焦点和未决操作。不得重新抢回焦点或重放。用户接管、监测失效或冲突时，原有暂停和观察失效规则继续生效。

遇到输入冲突可看 `conflict_reason`、`stage`。例如 `foreground_changed`、`target_thread_changed`、`input_changed`、`monitor_failed` 分别表示前台变化、目标线程变化、最后输入时间变化、无法可靠观测。它们描述监测信号，不能认定输入来自谁。回调前后、发送、验证和保存等待要结合实际送达判断。程序自身输入也可能导致保守暂停。

目前前台引用动作 `click`、`double_click`、`right_click`、`scroll` 缺乏可验证的物理命中证据。对已通过其他前置检查的目标，能力查询返回 `insufficient_evidence / physical_hit_unverified`，直接执行也在回调及发送前拒绝，查看 `info["evidence"]`。即使已有前台授权也不例外。后台语义动作、受限图案操作和已授权的聚焦或按键仍走各自检查。检查同窗菜单出现时，先用 `observe` 指定可唯一核实的新对象，并用 `verify` 检查预期变化。

## 富文本、节点和素材

`edit_segment(win,container,field,old,new,mode="background")` 只改容器中一个独立可编辑的文本叶子。执行前后检查父子顺序、类型、名称、标识及其他叶子的值。图片、素材标签和内嵌节点必须能独立识别。单体富文本、带对象替换字符的内容、不可观察的嵌入对象和不明编辑结构保持只读。外观或可访问性树不证明附件已在服务端持久化。

`canvas_index(view,nodes,groups=...,markers=...,links=...)` 依据已确认的选择器整理节点、屏幕边界和所属组。`markers` 将主图、历史、输入、素材、提示词、名称分别映射为 `main/history/input/asset/prompt/name` 的后代选择器。连线仅接受来自可靠图源的端点对。可选 `edge_labels` 只交叉核对明确的“源 ID → 目标 ID”标签。未在 `links` 中确认的端点或 `switch` 标签均被拒绝。不能靠图片距离推断关系或版本。没有证据的字段保留为空。

`Transform.measure(anchors)` 从至少两对已核实的画布点和屏幕点推算等比缩放、原点。可加入更多点交叉核对。`screen(xy)` 和 `canvas(xy)` 互转。发生缩放、平移或重排后重新测量。以 `transform=t` 建索引，按 `layout_moves(view,index,{node_id:(x,y)},t)` 生成平移建议。界面同时暴露节点边界和可后台拖动的叶子画布时，才允许 `move_motif` 通过单样本预检和完整复验执行单步平移。每次重取布局并重新确认。没有语义边界时只使用受限的画布接口。

只有当素材槽提供语义选择接口、可核对素材 ID 和用途且操作不触发生成时，才使用 `select` 并验证选定 ID。遇到无法证明的图层、应用私有文件、上传、消耗积分、生成、发布或删除时保留只读。没有内置的即梦或 LibTV 私有协议。

## 批量执行与诊断

```python
steps = renames([(selector, old_name, new_name) for selector, old_name, new_name in mapping])
preview = batch(win, steps, checkpoint)
# 在同一任务、已授权的明确映射上执行
report = batch(win, steps, checkpoint, apply=True, on_failure="pause")
```

`checkpoint` 选用当前项目独立文件。计划可包含 `id`、`needs`（仅依赖前项）、`where`、`verb`、`value`、`timeout_ms`、`mode`。纯文本用 `old`、`plain=True`，其他动作包括等待均需 `observe` 和 `expect`。进入编辑等临时步骤可设 `persistent=False`，最终验收只跳过这些明确声明的临时状态。默认遇错暂停。`skip` 只跳过未派发且不涉及权限、窗口身份或输入冲突的步骤，未满足依赖的步骤不能执行。`limit` 限制本次写入数。

批次开始前检查所有步骤。单次观察的 `ref_id` 和 `observation` 只用于本次只读投影和过滤，禁止放入 `where`、`observe` 或 `expect`。等待步骤也受此限制，队尾有非法条件时整批零派发，不建立检查点。

批次报告的 `items` 记录已完成步骤，`failures` 保留每项错误，`checkpoints` 按步骤 ID 列出已持久化的 `pending` 或 `done`。写入检查点失败时停止，即使指定了 `skip`。报告中的 `writes` 统计本次实际派发次数，包含送达未知的尝试。回读旧检查点和无需发送的步骤不增加次数。

最终整窗读取失败、快照不完整或验收比较抛错时，`final_error` 单独保留错误信息，`invalid` 列出未能通过验收的持久步骤。即使所有步骤都是临时状态，仍要求整窗读取完整。实际写入后最终验收失败，`delivery` 为 `acknowledged`，已有的 `unknown` 优先保留。直接调用也会暂停任务。先只读核对界面和检查点，确认后执行 `task.resume(inspected=True)`，再按原计划续做。新建队列无法解除暂停。

批次未完成时返回 `status="paused"`、`pause_reason` 和 `recheck_before_retry`。队列分别处理以下情况。

- 步骤失败（`failure`，包括跳过失败项后仍未完成）或最终验收失败（`invalid`）会终止队列并暂停任务，抛出 `batch_paused`。先核实实际效果与检查点，再显式恢复任务。
- 仅因达到主动设置的写入上限（`limit`）且计划还有剩余步骤时，队列以 `batch_limit` 停止，防止依赖项提前执行。单纯达到上限不会把任务标记为失败暂停。若其他窗口仍有未确认的保存，则必须先核实它们。恰好在最后一步达到上限且验收成功时正常完成。
- 两种队列错误均通过 `TaskError.info["batch"]` 保留批次报告。`completed` 只包含此前完整结束的队列步骤。使用原计划和原检查点续做，先完成批次再安排依赖步骤。

### 未决结果与拒发后的恢复

用户接管可能影响任务中的多个窗口。进入暂停时，任务立即撤销全部窗口及别名的观察令牌，清空最近视图、子树锚点和编辑器预热样本。手工激活窗口或取得可写的 `task.native` 也会使旧证据失效。已知虚拟化限制、窗口身份约束、已完成步骤和未决送达记录独立保留。

1. 先区分 `not_sent`、已进入发送和已确认完成。等用户交还控制权，核实原文档、业务记录及实际结果。局部读取可用于核对数值，相同旧值、ID 或父链均不能证明业务记录没有切换。
2. 只有普通暂停才可用 `task.resume(inspected=True)` 恢复。恢复本身不会派发，也不会让旧引用重新生效。明确重新请求时，若缺少有效整窗证据，入口会自行补查。交还后已取得的合格整窗观察，即使在恢复调用前取得，也可复用。接管期间前台读取的内容只供检查。
3. 若发现只暴露可见行，按独立业务身份证据规则处理。用户在其他应用中的输入也可能使复用条件不再满足。前台窗口及输入时间仅用于排除过期证据，不能替代业务身份、标题或发送前现场核验。无法确定送达时按下列断点规则核实。

`batch`、`native_renames`、`CheckboxPanel.set` 在锁内核对指定文件。不会自动搜索其他目录。新任务必须先加载原断点。结构有效的断点含有 `pending` 时，先按文件中记录的计划锁定整个任务，随后核对本次请求。标题、原生改名的观察深度、控件组身份或计划摘要不符均不能代替旧计划。此时 `window_changed` 的 `delivery` 和 `request_delivery` 都是 `not_sent`，`previous_delivery="unknown"` 表示先前操作待核实。原文件不变。

- 未决期间 `capability` 返回 `unknown`。允许只读核验，不能直接写入、访问可写适配器、启动另一队列或换计划、换文件继续。单独调用 `task.resume(inspected=True)` 不解锁。被阻止的队列不会调用回调，若附带 `source="blocking_checkpoint"`，则所列步骤属于阻塞它的断点。
- 先独立核实原文档和原记录，恢复原窗口实例、标题、深度和控件组。再在队列外用同一路径和完全相同的计划明确请求恢复。重新获取全部未决步骤的应用结果，全部匹配并持久化为 `done` 后才能执行尚未尝试的步骤。旧值未变、状态不明或其他记录恰好显示预期值均不能解除保护。原窗口已销毁或证据无法恢复时保留断点并人工核对，禁止盲目重跑。
- 每次发送前原子预记 `pending`，之后仍执行最后的身份和输入核验。仅在本次预记成功且明确没有进入发送调用时，原子撤销该步预记。原生批次只在允许发送的回调返回成功前撤销。先前的已完成项和真正未决项保持原样。核实正确身份及原值后可明确重提原计划，不会自动重试。
- `dispatch_started` 表示普通动作是否已进入发送调用。进入发送后即使抛错也不能凭错误文本撤销。超时、中断、更新或撤销失败时保留未决保护。撤销失败可见 `checkpoint_error`，本次输入仍可确定未发，断点却未成功更新。仅凭旧值不能判断另一进程是否已送达。

同一检查点持锁执行。只写计划摘要、步骤摘要、待确认和已完成状态。先持久化待确认，再发送。恢复时使用原计划、原进程实例和同一窗口，按实际状态核对。已成功或可能送达的步骤都不重放。应用重启、外部改名、旧值或计划变化时重新审查，禁止删除检查点后盲目重跑。最后重新观察整窗验收。检查点不包含明文，摘要仍应作为项目数据保护。

`TaskError.info` 提供问题代码、送达状态和恢复建议。区分缺失、歧义、暂不可用、不支持、身份变化、输入冲突、权限、未发送、未知、验证失败和超时。派发调用开始后若不能证明结果，保守标为未知。使用 `task.metrics()` 查看各阶段中位数和 P95、派发与验证次数、前台变化、重新定位和失败分布。验证耗时包含对应的读取，不要相加。进程启动时间需由外层调用计时。计数覆盖任务接口，直接使用底层适配器需另行统计。

## 二态复选框切换

用于标题已绑定、可以同时读取 UIA 和原生状态的 Win32 自动二态复选框。已知所需最终状态时，优先使用 `check`、`uncheck` 或 `CheckboxPanel.set`。切换要求用户或工作流明确知道旧状态，不能对未知状态取反。单项预检、批量预检、执行和回读均拒绝同时标记 checked 与 unchecked 的控件，以及 mixed、indeterminate 或 partially_checked 状态。读数矛盾时不能确认切换成功。

```python
box = {"role": "checkbox", "id": control_id, "name": caption}
plan = win.toggle(box, expected=old_checked)
# 仅在已有后台写入授权，且调用方确实要反转状态时执行。
result = win.toggle(box, expected=old_checked, mode="background")
```

- 同一入口也支持 `win.perform(box, "toggle", expected=old_checked, mode="background")`。`expected` 必须是布尔值。能力预检可批量复用完整观察，`native_check_pending` 表示仍需在写入时取得原生证据。预览本身不发命令。
- 执行时重新检查全局唯一的十进制自动化 ID、真实子窗口、父链、类型、所属进程和窗口标题。缺少 `checked` 标记本身不能证明未勾选。验证原生 `BM_GETCHECK`、UIA 状态和整窗投影一致后，复用随包 ABI 7 的单项面板操作。派发前最后一次比较完整控件证据，接管或条件改变时停止。
- 回执中 `verb` 表示明确的 `check` 或 `uncheck`。原生必须确认一次写入且返回对应的新状态。之后在原预算内重新取证至少两次，稳定间隔至少 130 毫秒。已通知但回执不明时，即使看到目标状态也不自动重发或解锁。已确认通知后如遇接管，须独立核实、明确交还并通过 `resume_verified` 重新验收。
- [上游 1.4.1 的状态切换](https://github.com/vercel-labs/agent-desktop/blob/e00ed7ab4b53e5dbbe2a01600783b33ca97fbd29/crates/windows/src/actions/toggle_state.rs) 还覆盖其他 UIA 提供程序。这里仅覆盖可独立验证的原生二态框。三态、开关、虚拟化列表和手绘控件不走此入口。未更换 DLL、构建来源或许可证。

### 应用内翻页与功能键

在绑定标题的窗口内，用角色和稳定 ID 指定已聚焦的控件。可附加名称。先预览操作。只有任务已获授权、目标窗口已在前台，且已确认该应用对指定按键的解释时，才可请求实际输入。不要通过尝试一组快捷键来发现效果。

```python
field = {"role": "textfield", "id": "pages"}
page = {"role": "tab", "id": "next"}
preview = win.press(field, "ctrl+pagedown")
# 已获本次切换页面授权，且下一页原本未选中时
result = win.press(field, "ctrl+pagedown", mode="foreground",
                   observe=page, expect={"selected": True})
```

`press` 复用 `perform(..., "key")`。只接受单个组合，默认只读。执行必须声明可观察的效果，沿用独立稳定回读和未决回执保护。应用行为和命令名称没有固定对应关系，示例的页面切换条件需按目标软件实际界面提供。预检成功不等于已核实原生键盘焦点。

最后一轮文档枚举也可能等待。枚举后再核对原 GUI 焦点句柄、菜单、捕获及按键状态，直接核实原窗口标题，再检查前台、线程、输入、授权、未决动作和原截止时间。证据不全或焦点改变时不派发。

新增 PageUp、PageDown 和 F1 至 F12 中原先缺少的功能键。F2 保留原有路径。新增键在发送前复查整窗、唯一焦点节点、控件及祖先、GUI 线程输入状态和效果前提。在可能阻塞的查询之后，再核实原文档、授权、任务状态、交互与剩余时限。目标消失、身份不明、用户接管、已有菜单或拖拽时停止。拒绝 Alt+F4、Ctrl+F4 及其修饰键扩展。Delete、Backspace、持续按下、全局快捷键和任意按键序列不在本入口的支持范围。超时或送达不明先核实，禁止重放。

键名按 [上游 Windows 键位映射](https://github.com/vercel-labs/agent-desktop/blob/e00ed7ab4b53e5dbbe2a01600783b33ca97fbd29/crates/windows/src/input/keyboard/keyboard_map.rs) 对照。继续使用随包 ABI 7，未新增外部依赖。本次键盘发送仅用模拟后端验证，实机物理输入和各应用快捷键的效果尚待验证。

### 后台滚动到列表项

在已核实窗口实例和文档标题的任务中，使用列表项的 AutomationId 和快照里实际的角色。Windows 适配器将 UIA ListItem 映射为 `option`，父列表对应 `list` 或 `listbox`。仅有相同的角色名不足以授权操作。先读取目标，不使用旧快照引用。成功只表示目标进入列表可见区域，不表示选中、打开或保存。

```python
row = {"id": item_id, "role": "option"}
preview = win.scroll_to(row)
# 仅在任务已授权滚动这个列表时执行一次
receipt = win.scroll_to(row, mode="background")
```

`perform(row, "scroll_to", mode="background", expect={"visible": True})` 使用相同验收。能力查询只读，不承诺系统一定提供运行时证据。预检、派发与回读都要求完整列表在每一层祖先容器的边界内。任一层被裁剪、隐藏或没有可核实的边界，就不能据此滚动或确认成功。写前独立查两次新鲜整窗视图，核对界面自动化列表项与父链。要求全局唯一、未受保护、非虚拟化且有 ScrollTo 能力。允许目标项本身在屏外，若父列表被隐藏、折叠、禁用或裁剪，仍会拒绝。树项和普通点击不享有此例外。已核实处于列表内部时不派发。

一次后台请求后，在原时限内用两次相隔至少 130 毫秒的新观察复核同一实例、屏外读数及矩形包含关系。缺少可核实的控件实例、状态或几何证据时不能确认成功。发生接管或回滚即暂停。送达未知不能通过界面读数补足，不自动重试，不转前台。已确认送达的交还沿用任务回执规则。旧回调入口不允许操作屏外项。
