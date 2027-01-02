# 应用与主窗口诊断

应用已经运行，精确窗口列表却为空时，先区分三件事。当前会话有没有匹配的进程，当前桌面向枚举开放了哪些顶层窗口，其中哪些有足够证据作为主窗口候选。例如排查 CC Switch 这类可以驻留托盘的应用，先核对实际 EXE 名和 PID。不要因窗口没列出来就重复启动、点击托盘、还原窗口或切换焦点。

## 最小查询

在技能目录中按需选择一条命令。示例名称和编号都要换成已经核对的目标。

```powershell
python -I -B scripts/check_desktop.py --list-apps
python -I -B scripts/check_desktop.py --list-windows --pid 456
python -I -B scripts/check_desktop.py --diagnose-app Demo.exe
python -I -B scripts/check_desktop.py --list-windows --app Demo.exe --pid 456
python -I -B scripts/check_desktop.py --diagnose-app Demo.exe --pid 456 --tray-window w-123 --icon-id 47
```

- `--list-apps` 每个进程一行，包含没有可见窗口的进程。同名实例不合并。`listed` 仅表示随包 DLL 的应用列表也列出了该 PID。
- `--list-windows` 返回顶层窗口，包括隐藏窗口和辅助窗。无名称筛选或只有 PID 时默认省略标题与 `exact`。在授权范围内确实需要跨应用标题时，才加 `--titles`。
- `--diagnose-app` 同时返回 `apps` 和 `windows`。它和列表的 `--app` 都按 EXE 文件名精确匹配，忽略大小写，不接受路径或通配符。指定名称时包含已核对的原生标题，可能带有文档信息，避免整份转发。
- 三种查询均只读。`ready` 表示查询成功，`delivery` 固定为 `not_sent`。查看 `status`、`next_check`、`complete` 和 `skipped` 再判断。默认总预算 5000 毫秒，`--timeout-ms` 接受 1–60000。同步系统调用不能强行中止，返回后检查剩余时间。超时或整份原生列表失败时不交付部分清单。

## 怎样判断

| 返回状态 | 意义及下一步 |
| --- | --- |
| `listed`、`multiple_instances` | 全局清单或同名多进程。先按应用、PID、创建标记核对目标，再逐行看状态。 |
| `candidate`、`multiple_candidates` | 有一个或多个初步候选。核对文档、窗口 ID 和进程实例。禁止按顺序、焦点或标题单独决定。 |
| `hidden`、`minimized`、`cloaked` | 分别检查可见标志、最小化状态、DWM 隐匿状态。仅记录原因，本入口不改变状态。 |
| `disabled`、`auxiliary`、`auxiliary_only` | 检查是否有属主窗、对话框、工具窗或禁止激活的窗口。沿 `owner_id` 复核，不据此推断模态关系。 |
| `zero_size`、`untitled` | 缺少非空尺寸或文档标题，不能据此附加。 |
| `hosted_frame` | 托管外框的归属可能不同。分看应用 PID 和可取得的 `frame_pid`，不把外框当应用主窗。 |
| `tray_confirmed`、`no_window` | 前者有图标证据，后者只说明进程存在且此次未枚举到顶层窗口。另查同名实例、单实例转交或应用自身的恢复方式。 |
| `not_running` | 本次完整查询的当前会话范围内未匹配。检查名称和 PID，不能据此判断其他会话。 |
| `permission`、`unavailable`、`unverified`、`window_changed` | 权限不足、无法读取、证据不全或观察期间身份变化。停止依赖原结果，检查权限、会话并重新核对。不得自动提权。 |

每个进程只给一个摘要。仍要看逐窗的 `visible`、`minimized`、`cloaked`、`enabled`、`tool`、`no_activate` 和 `owner_id`，以及进程的 `tray`。窗口清单是多次查询的合成结果。遇到进程退出、权限限制或未能确认会话归属时，`complete=false` 的结果不能用来排除其他目标。`skipped` 统计未能纳入的进程记录。即使完整，也只覆盖当前会话与当前桌面可枚举的范围，不含所有子控件或消息专用窗口。

### 托盘证据

仅在已知应用注册的 HWND 和数字 uID 时，连同 EXE、PID 传入。查询前后核对所有者 PID 和线程，并复核进程创建标记。仅当 [Shell_NotifyIconGetRect](https://learn.microsoft.com/en-us/windows/win32/api/shellapi/nf-shellapi-shell_notifyicongetrect) 对这对标识返回 S_OK 和非空矩形时记录 `tray=confirmed`。这只证明图标存在，不证明图标可见、主窗口可用或某种点击能恢复应用。归属不符时拒绝请求。缺少标识或查询没有肯定结果时保留 `unknown`。目前不枚举未知图标，也不支持只以 GUID 注册的图标。不要扫描编号、读取外壳进程内存或用隐藏窗口猜托盘状态。

## 在同一任务内附加

```python
from desktop_task import DesktopTask

def inspect_chosen(exe, pid, chosen_id, document_title):
    with DesktopTask() as task:
        data = task.inventory(exe, pid=pid, timeout_ms=5000)
        matches = [r["exact"] for r in data["windows"]
                   if r["window_id"] == chosen_id and "exact" in r
                   and r["title"] == document_title]
        if not data["complete"] or len(matches) != 1:
            return None
        record, = matches
        window = task.attach_exact(record)
        return window.inspect().query({}, fields=("role", "name"))
```

在已加入本技能 `scripts` 导入路径的 Python 进程中使用。目标 ID 和预期文档必须来自任务范围内的独立核对。只需诊断时止于 `task.inventory()`，可选 `titles=True` 或 `tray=("w-123", 47)`。附加时重新核对进程创建标记、PID、线程、窗口类别、主窗口条件及标题。发现已绑定窗口消失、实例更换或此前核实的窗口类别改变时废止旧身份，即使原编号和类别稍后恢复也不能再用。临时证据不足时撤销相关观察。调用者填错托盘 PID 不会废止实际归属仍正确的窗口。用户接管时不得沿用旧引用。诊断不授权写入，不解除暂停，不确认未决动作，不重放。

清单捕获的窗口类别和线程约束同一 HWND 的所有别名，附加、派发前及回执恢复都要复核。已证实的更换永久废止本任务的该窗口。快照明确属于该窗口且给出不同的有效 PID 或线程号，或交互监测直接捕获了线程更换，都会永久撤销同一任务内该清单实例的全部别名。编号复原、恢复普通暂停或重传旧记录都不能恢复。

清单读数正常后，核验器仍会独立读取原生 PID 和线程，检查进程映像、创建标记和读取末尾的归属。核验器先检查请求参数是否与已有绑定一致。只要原生查询确认实例不同，即使后续读取失败或线程编号变回原值，也会立即废止旧记录并撤销该窗口的授权。

同一任务的普通控件读取、画布定位与手势预检共用这条规则。适配器使用每次系统调用取得的进程号和线程号，在快照两侧分别核实，包括清单绑定前保存的方法。在归属变化已经得到证实时，后续即使恢复到原编号也要重新开始任务并独立核实目标。清单绑定后，即使 HWND、PID 和线程号相同，读取目标和实际写入前仍要核对窗口类别、进程映像与创建时间。独立批次的每个动作均复核进程实例。临时无权或证据不足会阻止本次操作并撤销过期观察，不能单凭读取失败认定发生了替换。

普通窗口列表仍只返回应用、窗口编号、PID 和标题。任务在原生记录释放前复制创建标记，待整份列表解码成功并释放后核验。只有一次出现的有效矛盾标记也能使原实例永久失效。缺失或格式无效的标记不能单独证明换主。返回错误报告不会丢失已经核实的换主证据。任务暂停、等待保存或送达未知时，先前取得的适配器不能继续派发。

参数填错、临时无权限、缺少读数、其他窗口的快照或文档标题变化会阻断当次核验。仅凭这些情况无法断定窗口换主。按编号附加仍核对整个列表的重复与消失，但其他已废止的同名实例不阻断该编号。整窗与子树观察都绑定输入环境，接管后刷新整窗再请求子树。

原生窗口列表中的进程号、有效创建标记及控件快照中明确属于目标窗口的进程号和线程号，也会与任务记录核对。前后两次系统查询一致，不能抵消中间取得的换主证据。缺失或无效的标记不能证明换主。列表中的其他窗口仍可只读检查。

**清单中途失败时如何处理**

- 系统已读到的有效归属证据立即与本任务的绑定比较。确认 PID、线程、窗口类别、进程映像或创建时间已换，即使随后取位置或样式失败、枚举中断或预算耗尽，旧别名、观察、窗口授权和相关回执仍永久失效。任务不会把不完整的列表当作成功结果。原生列表依旧只有整表解码成功、释放后才能提供证据。
- 所属线程查询没有返回有效编号时，先保留错误码再查窗口是否仍在。窗口仍在且仅访问受限时返回 `permission`，其他缺证返回 `unavailable`，清除过期观察并阻止这次操作。权限恢复后重新核实原身份，另行明确请求。确认已消失的窗口不能复用旧身份。
- 重新查询成功不能解除送达未知、待确认保存或接管暂停。不要根据一次读取错误自动重试写入。

- 在系统枚举回调中，若窗口线程查询失败且系统确认该窗口已消失，立即撤销对应绑定。查询筛选条件、后续枚举失败和句柄号复用都不会恢复它。其他窗口仍按各自的证据处理。
- 进程的创建时间和终止状态分开检查。清单和再次核验都在原查询句柄上读取退出码。已确认进程退出时，即使清单中途失败，也撤销该进程的全部旧窗口、观察和授权。
- Windows 在进程运行中不保证退出时间字段的内容。退出码 259 既可表示运行中，也可能是程序自己的退出码。若同时有非零退出时间，只在此时另外申请仅有同步权限的句柄，确认两个句柄对应同一个内核对象后做一次零等待查询。拒绝访问、对象无法比对或等待结果不可靠时不确认当前目标，不凭时间值永久废止身份。不提权，不结束进程。
- Windows 接口依据见 [GetProcessTimes](https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-getprocesstimes)、[GetExitCodeProcess](https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-getexitcodeprocess)、[CompareObjectHandles](https://learn.microsoft.com/en-us/windows/win32/api/handleapi/nf-handleapi-compareobjecthandles) 和 [WaitForSingleObject](https://learn.microsoft.com/en-us/windows/win32/api/synchapi/nf-synchapi-waitforsingleobject)。

## 替代进度

| 能力 | 本阶段已有证据 | 保留差异 |
| --- | --- | --- |
| `list-apps` | 随包 ABI 7 应用列表加当前会话进程表。自建同名实例、隐藏和无窗对照 | 按进程输出，未做上游 CLI 格式兼容验收 |
| `list-windows` | 全局或按应用、PID 过滤。自建多窗口、辅助窗和最小化对照 | 仅顶层，未验证全部宿主框架及跨会话场景 |
| 托盘诊断 | 自建真实图标、错误编号、错误进程对照 | 需已知标识，不提供点击、自动发现或恢复 |
| 精确附加 | 对可核验的候选复用[只读查询](read-only.md)，重新校验后才能检查控件 | 清单本身只读。另见[授权启动、单实例转交及重定位](application-lifecycle.md) |

参阅[构建与来源](window-build.md)。本阶段未在用户实际应用上执行交互。

## 最小化窗口的独立凭据

按应用查找时，最小化窗口若同时具备可核验的窗口、标题、所属线程、类别及进程创建实例，可出现 `restore`。这类窗口仍不是普通候选，不提供 `exact`。只能按[窗口状态说明](window-placement.md)在当前任务内重新核验后显式还原。全局省略标题的查询不返回该凭据。应用只在托盘运行或隐藏时不套用本流程。
