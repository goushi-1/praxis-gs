# 移动窗口和调整大小

用应用清单中的 `exact` 记录或 `task.attach_running` 取得已核实的主窗口。只接受标题、进程创建时间、窗口类别、所属线程均可复查的有效实例。若有多个候选，应先独立确认目标窗口 ID。普通文本标题不能单独确定窗口。

```python
def inspect_layout(task, record):
    win = task.attach_exact(record)
    return win.placement(), win.window_op("resize", width=800, height=600)


def move_authorized(task, record, x, y):
    win = task.attach_exact(record)
    return win.window_op("move", x=x, y=y, mode="background")


def resize_authorized(task, record, width, height):
    win = task.attach_exact(record)
    return win.window_op("resize", width=width, height=height, mode="background")
```

- 默认 `read`。只读查询返回 `observed`，移动或调整大小的预览返回 `planned`。两者均未发送动作，也不代表已获写入授权。已有用户授权的窗口整理任务用 `DesktopTask(write=True)` 和 `mode="background"`。不自动激活、还原或选择其他窗口。
- `before`、`target` 和成功后的 `after` 都按左、上、宽、高排列，表示虚拟桌面中的物理像素外框，含不可见边缘。移动接受有符号整数坐标，调整大小接受正整数像素。只更改指定的两个分量。任务内切换线程 DPI 感知上下文，离开调用即还原，不改进程或系统配置。
- 仅操作正常显示、可用、无所有者的主窗口。拒绝隐藏、最小化、最大化、被模态框阻塞的目标。移动到另一块屏幕时须将目标外框完整放入当前某一显示器。暂不支持跨屏铺开、显示器间空隙、桌面外放置。应用响应 DPI 变化而自行改尺寸时不确认成功。
- 缩放可能让旧式应用无法表示某些物理像素。预览和派发前均检查窗口 DPI 类型、窗口 DPI 和目标显示器的缩放。对受缩放影响的目标，将相对显示器原点的坐标或尺寸往返换算。已知无法精确表示时返回 `policy_denied / not_sent` 和 `evidence="dpi_roundtrip"`，不会擅自取整或改发邻近位置。不同 DPI 下应用仍可能自行调整外框，最终必须精确回读。
- 派发前再次核对显示器清单、目标身份、原框、任务权限及输入。计划与当前相同返回 `already / not_sent`。窗口变化使旧坐标和引用不再可信，写入前撤销所有旧观察。之后重新观察目标。
- 一次外框取证中的每次完整窗口读取都必须确认目标仍可用，包括精确列表、标题之后的身份复查。禁用、隐藏、最小化、被其他窗口拥有或无法核实可见性均会中止本次操作。这些临时状态本身不证明窗口被替换。
- 在最后一轮窗口取证后再次核对显示器布局与目标 DPI。验收时也在每轮取证后对比布局。确认变动时不接纳新布局或改发邻近坐标。派发前拒绝为 `not_sent`，已派发而不能核实则为 `unknown` 并暂停。系统读取和窗口移动之间没有跨进程的原子保证。
- 首轮完整核验目标外框后才开始 130 毫秒计时。用于确认的下一轮取证必须在这段时间过后才开始。期间仍轮询，发现回滚立即停止。提前取得的外框不会因为后续标题、身份或显示器查询较慢而成为合格的第二次观察。
- 复用任务写锁和 ABI 7 原生操作。原生成功后，窗口列表与 Win32 外框必须相符，且至少两次独立读取精确满足目标并相隔至少 130 毫秒，才返回 `verified / confirmed`。只确认外框，不确认内容或文件保存。
- `timeout_ms` 为共享预算，默认 3000 毫秒。同步原生调用无法硬中断，迟到的返回不能确认成功。输入或前台改变立即暂停。已进入原生调用而结果未知、回滚或超时，按 `unknown` 保留暂停和 `recheck_before_retry`。可只读核对实况，普通 `resume` 不会解除未决保护。不得直接重放。
- 当前只提供 Python 入口。窗口状态切换、任意布局、CLI 和 MCP 兼容需分别验收。上游依据与调用约束见[构建记录](window-build.md)。
