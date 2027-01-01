# 本机运行诊断

从已安装的技能目录运行。三个选项互斥，均只输出本机 JSON 报告，不启动应用、不创建可派发的控件引用、不读取窗口文本或像素，也不自动请求系统权限。

```powershell
python -I -B -X utf8 scripts/check_desktop.py --version
python -I -B -X utf8 scripts/check_desktop.py --permissions
python -I -B -X utf8 scripts/check_desktop.py --status
```

诊断错误按随包 DLL 的错误码报告。权限检查本身超时返回 `timeout`，无法判定的错误返回 `unavailable`，均不表示已获取授权或用户拒绝。原生回执若明确显示送达不确定，仍以未决保护为先。

| Python 任务入口 | 检查内容 | 使用限制 |
|---|---|---|
| `task.version()` | 实际加载的随包 Windows x64 DLL 输出的产品版本、目标和协议。另列 Python、ABI 和已验证的 DLL 摘要 | `version` 表示上游构建版本，不表示已实现所有操作 |
| `task.permissions()` | 当前进程的 UI Automation 初始化结果以及显示器存在性 | 不枚举用户窗口。无显示器时录屏状态为未知。存在显示器仅说明传统取图路径没有单独授权步骤，不验证任何窗口的访问权 |
| `task.status()` | 版本、权限和当前 Python 任务的写模式、暂停、未决断点、未知送达与待保存数量 | 不提供其他任务的状态，不打开原版会话数据。命令行每次新建只读任务 |

命令成功时退出码为 0，数据在 `data`。终端的 `ready` 只表示查询成功。即使 `accessibility` 为 `denied` 或 `unknown`，报告也可以正常读出。无法加载、协议不符或诊断出错时返回 2，检查 `error.code` 和 `error.stage`。先核对完整安装、交互式桌面、用户会话和应用的权限级别。诊断不更改写入授权，不回放操作或解除暂停。旧版 CLI、npm 和自定义 DLL 路径均无需提供。

## 构建依据与区别

沿用[原有 ABI 7 构建及许可证](window-build.md)。读取[版本回执](https://github.com/vercel-labs/agent-desktop/blob/e00ed7ab4b53e5dbbe2a01600783b33ca97fbd29/crates/ffi/src/commands/version.rs)后释放原生字符串，包括失败时返回的字符串。使用[原生权限探测](https://github.com/vercel-labs/agent-desktop/blob/e00ed7ab4b53e5dbbe2a01600783b33ca97fbd29/crates/ffi/src/adapter.rs)与[Windows 平台报告](https://github.com/vercel-labs/agent-desktop/blob/e00ed7ab4b53e5dbbe2a01600783b33ca97fbd29/crates/windows/src/system/permissions.rs)的显示器条件。未实现上游 `--request` 或 `--guide`，不尝试提权。为隔离调用方的会话目录，未调用会读取持久化引用的[原版 status](https://github.com/vercel-labs/agent-desktop/blob/e00ed7ab4b53e5dbbe2a01600783b33ca97fbd29/crates/core/src/commands/status.rs)。

## 命令与指南查询

在当前 Skill 目录下执行。以下请求均为只读，无需外部 CLI 或联网。

```powershell
python -I -B -X utf8 scripts/gs_desktop.py skills list
python -I -B -X utf8 scripts/gs_desktop.py skills path
python -I -B -X utf8 scripts/gs_desktop.py skills get desktop --full
python -I -B -X utf8 scripts/gs_desktop.py skills get platform --reference window-inventory
python -I -B -X utf8 scripts/gs_desktop.py version --json
python -I -B -X utf8 scripts/gs_desktop.py status --json
python -I -B -X utf8 scripts/gs_desktop.py permissions --json
```

`skills get` 输出 Markdown。加 `--json` 后和其他命令一样返回 `ok` 和 `data`，退出码为 0。错误退出码为 2，返回 `ok=false`、`error.code` 和 `error.delivery=not_sent`。未知参数或指南为 `invalid_input`。随包文件缺失或读取不完整为 `guide_unavailable`，不返回半份指南。已有 `check_desktop.py` 继续使用原报告格式。

Python 从 `desktop_guides` 导入 `skills`，例如 `skills("get", "windows", reference="runtime")`。查找接受 `desktop`、`windows`、`platform`、`ffi` 和列表给出的别名。参考页只接受该指南列出的相对名称、文件名或不含扩展名的短名。`--ref` 与 `--reference` 等价，不能和 `--full` 同用。指南读取不启动桌面适配器，也不读取其他 Skill 或会话资料。

与上游的差异包括 `skills path` 报告 `location=skill`，内容来自本次 GS 安装。通用与 Windows 指南包含 GS 入口和使用边界。FFI 指南仅涉及随包 DLL 的实际构建和接入。此处没有嵌入原版完整文档，也不提供其他操作系统指南。
