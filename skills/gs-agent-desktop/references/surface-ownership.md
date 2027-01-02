# 子窗口与弹窗归属

应用内有多个同名文档时，先用[应用清单](window-inventory.md)独立确定原窗口。使用该窗口的 `exact` 记录附加，保留同一任务和实例。若弹窗出现后已无法确定原窗口，停止，不能凭当前焦点、进程或标题认领。

```python
def inspect_family(task, record):
    win = task.attach_exact(record)
    result = win.owned_surfaces(children=True, limit=256, timeout_ms=3000)
    return result["items"], result["unattributed"]
```

- 默认 `children=False`。先核实窗口、标题、进程创建标记、线程及类别。只接受能沿 Win32 所有者关系逐级回到原窗口的顶层窗口。主窗口的 `relation` 为 `root`，从属窗为 `owned`，`owner_id` 是直接所有者。
- 需要 Win32 子窗时设置 `children=True`。仅枚举已经核实的窗口下的子窗，通过父窗口关系验证每一级，`relation` 为 `child`，`parent_id` 是直接父窗口。不会把 UIA 树里的每个节点都当作 HWND。
- 默认 `classify=True` 同时查询进程的原生界面分类。仅需确定所有者和父子关系时可显式使用 `win.owned_surfaces(children=True, classify=False)`。此时仍要完成两轮窗口归属核实，跳过进程级 UIA 和菜单分类，返回 `classified=False`、`unattributed=None` 及空分类列表。不能据此断言没有菜单或模态框。启用分类时，若分类超时不会自动降级。
- 随包 DLL 的 `window`、`focused`、`sheet`、`popover` 或 `menu` 分类只有在同一进程且窗口号精确对应时才写入 `kinds`。`unclassified` 保存无法分类的项目。`unattributed` 是无法归入目标的进程级界面条目数，包括无关兄弟窗口。原窗口不可操作不能单独证明存在模态对话框。
- 若子窗编号曾属于任务绑定的顶层窗口，读取到 PID、线程或类别矛盾后立即废止原身份。即使后续查询父链失败，旧授权也不能继续使用。单次无权读取仅阻断当次核验。
- 两轮结果在同一期限内必须一致。完成分类及子窗遍历后，再核对整组窗口、主窗身份、各级所有者和子窗父链，不重复做语义分类。嵌套核验若已读到相关窗口的归属矛盾，即使随后恢复也拒绝整批并使相关旧观察失效。关闭分类时同样检查。返回条目上限为 1 到 1024，超出、身份改变、出现环、子窗父链不全或接管时停止，不交付部分列表。缺少所有者链的顶层候选不会归入目标。
- 请求子窗时，保存本轮查询范围内各顶层窗口的子窗成员、直接父窗和可用状态，包括同一任务嵌套查询实际读到的变化。即使之后恢复原状，外层查询仍拒绝发布矛盾的结果并作废相关观察。普通层级查询和带语义分类的查询使用同一规则。未请求子窗时不额外遍历。
- 只返回归属线索，不含标题、内容和操作引用。未知、不可枚举、跨进程或尚未建立 HWND 的界面仍需独立核对。只读判断不能授权点击、关闭弹窗或继续写入。必要时可用原有 `win.process_surfaces()` 查进程级候选。

本项覆盖 `list-surfaces` 的 Windows 归属核验。尚未验证所有真实程序的菜单、输入法、浮层、模态框或 UWP 宿主。
