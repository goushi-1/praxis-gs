# 窗口位置、大小与显示状态

## 移动与调整大小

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
- 每轮只比较本任务、本窗口在同一物理坐标系内的读数。精确列表、独立外框和该轮身份核验中已读到的外框必须一致。任何一次矛盾都会否决这轮结果，即使窗口随后回到原位。派发前发现变化为零调用，允许重新观察。已派发后出现矛盾则暂停，额外只读诊断只能区分持续变动和短暂变动，不能补发或改判成功。单纯移动不废止窗口身份。不同轮次的坐标记录独立，正常移动不用与派发前的旧位置相同。
- 在最后一轮窗口取证后再次核对显示器布局与目标 DPI。验收时也在每轮取证后对比布局。确认变动时不接纳新布局或改发邻近坐标。派发前拒绝为 `not_sent`，已派发而不能核实则为 `unknown` 并暂停。系统读取和窗口移动之间没有跨进程的原子保证。
- 首轮完整核验目标外框后才开始 130 毫秒计时。用于确认的下一轮取证必须在这段时间过后才开始。期间仍轮询，发现回滚立即停止。提前取得的外框不会因为后续标题、身份或显示器查询较慢而成为合格的第二次观察。
- 复用任务写锁和 ABI 7 原生操作。原生成功后，窗口列表与 Win32 外框必须相符，且至少两次独立读取精确满足目标并相隔至少 130 毫秒，才返回 `verified / confirmed`。只确认外框，不确认内容或文件保存。
- `timeout_ms` 为共享预算，默认 3000 毫秒。同步原生调用无法硬中断，迟到的返回不能确认成功。输入或前台改变立即暂停。已进入原生调用而结果未知、回滚或超时，按 `unknown` 保留暂停和 `recheck_before_retry`。可只读核对实况，普通 `resume` 不会解除未决保护。不得直接重放。
- 当前只提供 Python 入口。任意布局、CLI 和 MCP 兼容需分别验收。上游依据与调用约束见[构建记录](window-build.md)。

## 最小化、还原与最大化

`win.window_op("minimize")` 和 `win.window_op("restore")` 默认只预览，在已有任务写入授权时指定 `mode="background"` 才会改变窗口状态。后台只允许对非前台主窗口发出不激活命令。目标已经在前台时先停止，避免最小化它导致桌面自动选择其他前台程序。预览中的 `route` 描述执行所需模式，不承诺已有授权。

上游可操作列表可能省略最小化的窗口。按 EXE 查询[应用清单](window-inventory.md)，核对目标 PID、实例、文档和窗口号。在同一任务内使用该行的 `restore`，它只能用于还原。不要将它传给控件操作或当成 `exact`。还原后重新取得当前可操作清单。

```python
def restore_selected(task, app, pid, wid, apply=False):
    info = task.inventory(app, pid=pid)
    target, = [row for row in info["windows"]
               if row["window_id"] == wid and "restore" in row]
    return task.restore_minimized(target["restore"], mode="background" if apply else "read")
```

没有完整标题、线程、类别和进程实例证据时，停止。还原后允许回到原来的正常或最大化状态。若处于最大化，显式还原会要求正常大小。标为隐藏、禁用、工具窗、从属窗口或仅托盘驻留的程序不具备这个入口。不得用缺少可操作窗口推断启动失败。

最大化使用会激活目标的上游路径。只允许已在前台且该任务获准执行 `maximize` 的精确窗口，不会自动切换焦点。用户已经授权目标窗口的前台整理时，可在原任务范围登记一次。

```python
def maximize_active(task, window):
    task.allow_foreground(window, actions=["maximize"], authorized=True)
    return window.window_op("maximize", mode="foreground")
```

最小化和从最小化还原是异步操作。收到请求后如果窗口仍处于原状态，只核对归属、可用性、文档、输入与期限，避免在状态切换期间对比两种不同状态的外框。旧状态不计作成功样本。一旦取得首次有效目标状态，后续回滚或身份冲突立即停止。只做只读复核，不补发命令。

状态切换同样检查每一轮的主窗口资格。仅在过渡检查中允许正常或最小化状态之间切换。最小化期间若目标失去可用性，不能因为已有还原记录而绕过。显示器布局在每轮取证后复核，确认样本整轮开始时间必须晚于第一次匹配结束至少 130 毫秒。

状态操作使用与外框相同的写锁、共享期限、输入冲突监测、单次派发、至少 130 毫秒稳定回读及未知送达保护。切换时回执的 `before` 和 `after` 是显示状态。授权、任务就绪及身份在发送前再次检查。拒绝自动切换至前台、重复发送或按相同标题替换目标。
