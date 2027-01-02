# 单次只读查询

这组命令在一次调用内使用一份新的只读任务。打印结果为 JSON，成功时读取 `data`，失败时检查 `error.code`。失败不会请求输入或给出半份验收结果。

```powershell
python -I -B -X utf8 scripts/gs_desktop.py list-displays
python -I -B -X utf8 scripts/gs_desktop.py list-apps --app Demo.exe
python -I -B -X utf8 scripts/gs_desktop.py list-windows --app Demo.exe --pid 1234 --titles
```

确认授权范围、PID 和文档后，将选定的 `windows` 行下完整的 `exact` 对象以 UTF-8 JSON 经标准输入传入。不要用标题、候选顺序或旧引用代替选择。缺少 `exact` 时先按[窗口清单](window-inventory.md)重新诊断。以下示例假定 `$exact` 是已经确认的单个对象，PowerShell 到 Python 的管道已经能无损传递 UTF-8。

```powershell
$record = ConvertTo-Json -InputObject $exact -Depth 12 -Compress
$record | python -I -B -X utf8 scripts/gs_desktop.py list-surfaces --target-stdin
$record | python -I -B -X utf8 scripts/gs_desktop.py snapshot --target-stdin --depth 8 --limit 30
$record | python -I -B -X utf8 scripts/gs_desktop.py find --target-stdin --role textfield --fields id,role,bounds
$record | python -I -B -X utf8 scripts/gs_desktop.py get value --target-stdin --id field0 --role textfield
$record | python -I -B -X utf8 scripts/gs_desktop.py is focused --target-stdin --id field0
```

```python
from desktop_queries import observe

def query_in_one_task(task, exact):
    return observe(task, "find", exact, where={"role": "button"}, limit=20)
```

- `snapshot` 和 `find` 读取一页，`count` 是当前树里的匹配数，`clipped` 为真时还有未返回行。`partial` 或 `virtualized` 涉及覆盖范围。要在原观察中分页、查看子树或参与后续写入，请改用[任务内观察](read-only.md)。单次命令不缓存内容，不输出过期游标或可派发引用。
- 选择器采用精确条件 `--role`、`--id` 和 `--name`。除 `snapshot` 外至少指定一项。`--depth` 取 1 至 64，页大小取 1 至 200。查询时限包含重新附加、快照、筛选及最后一次身份核验。同步调用不可硬中断，返回过晚时不交付结果。
- `get` 支持 role、title、text、value、states、bounds。title 为控件名称。text 可退回可读名称，不能据此确认字段为空。value 保留空字符串和空格。缺失时停止。坐标来自快照，`live=false`，不表示物理命中。
- `is` 支持 visible、enabled、checked、focused、expanded 和 selected。无可靠状态、互相矛盾或勾选状态为混合时，`applicable=false` 且 `result=null`。从根到目标的任一节点有 visible=false、hidden 或 offscreen 证据时，保留边界的控件仍不可见。可见标记与隐藏祖先、离屏状态或显式不可见标记矛盾时返回未知。可见性不证明未被遮挡。对焦点和选中状态，完整状态列表没有对应标记且无独立布尔值时返回假，列表缺失则返回未知。
- 两种单项查询都需要完整覆盖、唯一且未受保护的目标。新鲜观察仍只能证明本次读取。脚本不接受跨进程旧引用，不采用历史属性填补缺失，也不替代动作后的稳定核验。窗口、输入环境或权限改变时重新核实。
- 接口对照上游 [get](https://github.com/vercel-labs/agent-desktop/blob/e00ed7ab4b53e5dbbe2a01600783b33ca97fbd29/crates/core/src/commands/get.rs) 和 [is](https://github.com/vercel-labs/agent-desktop/blob/e00ed7ab4b53e5dbbe2a01600783b33ca97fbd29/crates/core/src/commands/is_check.rs)。本入口使用 GS 精确窗口记录和快照，尚未提供跨命令会话存储或单独的实时元素边界读取。

## 按进程列出界面

只有在任务允许查看目标进程的其他窗口时才使用 `list-surfaces`。命令使用精确窗口记录确认进程及文档身份。输出中的 `scope` 为 `process`，`pid` 为该进程，`surfaces` 保留进程范围的候选。默认省略标题，授权范围包含这些标题时可以加 `--titles`。需要限制时间时使用 `--timeout-ms`，默认 3000 毫秒。原生读取可能阻塞，晚到的结果不会交付。

- 同一个 `id` 可以同时有 `window`、`focused` 或 `sheet` 等不同 `type`。另有 `menu` 和 `popover`。项目数 `item_count` 可能为零或缺失。保留 `unclassified` 指明的未读分类，不能据此断定菜单或对话框不存在。
- 结果没有动作引用。界面标签、同名窗口和同进程都不能证明弹窗归属。使用之前仍要核实窗口和控件。身份或交互上下文改变时拒绝整批结果，不发送输入。
- Python 入口为 `desktop_queries.list_surfaces(task, exact, titles=False)`。沿用随包 ABI 7 的 `list_surfaces_exact` 及既有释放机制。参考上游 [list-surfaces](https://github.com/vercel-labs/agent-desktop/blob/e00ed7ab4b53e5dbbe2a01600783b33ca97fbd29/crates/core/src/commands/list_surfaces.rs) 和 [Windows 分类](https://github.com/vercel-labs/agent-desktop/blob/e00ed7ab4b53e5dbbe2a01600783b33ca97fbd29/crates/windows/src/tree/surface_inventory.rs)。GS 要求经标准输入提供完整 `exact`，未提供仅凭应用名或前台窗口选择的方式。
