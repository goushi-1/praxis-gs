# Windows 任务、节点与批量编辑

适用于安装了完整技能的 Windows x64 环境。沿用随包 DLL 和 Python 标准库。下面的调用从本技能 `scripts` 目录导入。只有开头的只读代码适合直接检查。写入和前台授权示例必须对应用户当前任务。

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
- `view.query(q)` 可多次使用。默认限制输出并省略值。额外字段投影在 Python 侧完成，不能减少该次原生遍历。需要刷新一个已确认的根时使用 `win.inspect(subtree={"id":"group-01"})`。根须有上一份整窗观察分配的合格引用。上游在无法直接解析根时会读整窗再裁剪。用 `a.diff(b, q)` 比较同一范围和深度的观察。唯一 ID 优先，其他项按位置呈现，位置差异仅供排查。
- 用 `task.wait_window(app,pid=pid,title=title)` 等待窗口。用 `win.wait(q,lambda n: n["focused"] and n["editable"],timeout_ms=2500)` 等待状态。每次重新读取，条件满足即返回。等待保存时匹配应用的已保存标志，不能用输入成功推断。超时针对观察或验证阶段，原生派发仍有自己的超时与交互锁。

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

`write=True` 仅允许该任务请求写入。默认模式为 `read`。优先使用 `background`，不自动降级或提升。每次写入前重取完整观察、唯一匹配并验证归属。纯文本替换只接受已知旧值，按值回读，不借助剪贴板。节点或分组名称若是独立文本框，沿用相同入口。临时编辑器应先核实进入编辑的动作，等待目标出现，再替换并验证提交后的外层名称。

| 操作 | 参数与限制 |
| --- | --- |
| 原生选择 | `win.perform(q,"select",value="Review",mode="background")`。用已公开选项名和当前值或选中状态验证。后台不尝试打开已声明折叠弹出菜单的控件。 |
| 受控操作 | `click`、`check`、`uncheck`、`expand`、`collapse`、`scroll_to`。能力和送达受上游及 Windows 提供方限制。 |
| 右键、双击和滚动 | `right_click`、`double_click`、`scroll`。滚动示例为 `value=["down",2]`。双击要求前台授权。实际滚动方式由上游选择。 |
| 焦点及组合键 | `focus`、`key` 仅限已授权前台。按键只针对已聚焦的唯一目标，例如 `value="ctrl+a"`。禁止借助系统切换快捷键绕过范围。 |
| 拖拽 | 在同一任务中通过 `task.native` 调用 [单样本画布接口](../SKILL.md)。仅在已授权的写入任务、无暂停状态时获取底层适配器。不要把它当作前台授权。 |

点击、右键、双击、滚动、按键等操作必须提供 `verify`，回调接收重新读取的节点并返回布尔值。动作后应观察另一个节点时传入 `observe` 选择器。不要用始终为真的回调。无法取得独立结果时保留只读。

只有在明确知道后台不支持、之前没有未确认送达、用户已授权前台交互的条件下，才在当前 `with` 内登记授权。根据授权原文选择最小范围。

```python
task.allow_foreground(win, actions=["activate", "focus"], scope="window", authorized=True)
win.activate()
win.perform(field, "focus", mode="foreground")
```

`window` 限当前窗口和可选标题，`app` 限本次同一个应用进程，`task` 限当前任务。授权只覆盖列出的动作，退出任务后失效。未单独授权 `activate` 时不可主动切换窗口。前台动作可能移动指针、改变焦点。代码检查窗口、目标线程和前台，前台模式还观察最后输入时间，不记录键值。检测冲突后停止后续步骤。轮询可能漏掉瞬时变化，已进入系统的同步调用无法撤回。系统可能把程序自己的合成输入也计入最后输入时间，此时同样暂停。只在独立核对后调用 `task.resume(inspected=True)`。不尝试抢回焦点。原版 CLI 仍可独立使用，禁止在未确认结果时换入口重发。

## 富文本、节点和素材

`edit_segment(win,container,field,old,new,mode="background")` 只改容器中一个独立可编辑的文本叶子。执行前后检查父子顺序、类型、名称、标识及其他叶子的值。图片、素材标签和内嵌节点必须能独立识别。单体富文本、带对象替换字符的内容、不可观察的嵌入对象和不明编辑结构保持只读。外观或可访问性树不证明附件已在服务端持久化。

`canvas_index(view,nodes,groups=...,markers=...,links=...)` 依据已确认的选择器整理节点、屏幕边界和所属组。`markers` 将主图、历史、输入、素材、提示词、名称分别映射为 `main/history/input/asset/prompt/name` 的后代选择器。连线仅接受应用提供的端点对，或 `edge_labels` 指向的明确“源 ID → 目标 ID”标签。不能靠图片距离推断关系或版本。没有证据的字段保留为空。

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

同一检查点持锁执行。只写计划摘要、步骤摘要、待确认和已完成状态。先持久化待确认，再发送。恢复时使用原计划、原进程实例和同一窗口，按实际状态核对。已成功或可能送达的步骤都不重放。应用重启、外部改名、旧值或计划变化时重新审查，禁止删除检查点后盲目重跑。最后重新观察整窗验收。检查点不包含明文，摘要仍应作为项目数据保护。

`TaskError.info` 提供问题代码、送达状态和恢复建议。区分缺失、歧义、暂不可用、不支持、身份变化、输入冲突、权限、未发送、未知、验证失败和超时。派发调用开始后若不能证明结果，保守标为未知。使用 `task.metrics()` 查看各阶段中位数和 P95、派发与验证次数、前台变化、重新定位和失败分布。验证耗时包含对应的读取，不要相加。进程启动时间需由外层调用计时。计数覆盖任务接口，直接使用底层适配器需另行统计。
