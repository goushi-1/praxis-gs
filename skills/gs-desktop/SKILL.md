---
name: gs-desktop
description: "在 Windows 上维护 Vercel agent-desktop，核对程序与技能版本，诊断权限、重复调用和等待耗时，设计可复测的桌面工作流。普通桌面操作沿用现有工具。"
---

# gs-Desktop

先弄清用户要更新程序、核对操作说明，还是缩短某个任务的完成时间。三者可以分别验证。沿用任务已有的工具选择和操作权限。

## 版本与状态

- 用 `Get-Command agent-desktop -All` 确认当前入口。核对启动脚本指向的可执行文件。用 `agent-desktop version` 的 `data.version` 识别程序版本，外层 `version` 表示输出协议。若有多个副本，先明确客户端实际调用哪一个。
- 运行 `agent-desktop status`。记录返回的错误码和阶段。遇到 `PERM_DENIED`，区分状态文件所有者、目标程序权限和非交互会话。仅当错误指向状态目录时，检查 `AGENT_DESKTOP_HOME` 或默认的 `~/.agent-desktop`。若提示所有者不匹配，在子进程内将该变量指向当前用户拥有的全新绝对路径，保持其他条件不变再查。保留旧目录的权限和内容。新路径不会继承旧会话和引用。切换到它后重新观察。
- 状态能读，操作仍可能被交互锁拒绝。遇到 `lease_directory_untrusted` 或 `lease_integrity_denied` 时，核对本机返回的路径、进程权限和 `ProgramData` 下当前用户专属的锁目录。状态目录和锁目录分开管理。确认无占用、范围明确且获准后才处理旧目录，保留可恢复副本，让程序用日常账户重建。不要绕过锁或放宽访问权限。用独立测试窗口核对一次实际效果和前台焦点。
- 运行 `agent-desktop skills get desktop` 和 `agent-desktop skills get platform` 查看程序自带的说明。核对外部 Skill 的本地修改、管理来源和文件清单。比如 1.3.1 的两个技能还有 references 子目录，1.4.1 把说明收进了各自的入口。升级前要评估遗留文件与自定义链接，别覆盖用户的修改。
- 查更新时分别确认 npm 的 latest 标签和 GitHub 正式发布。来源不一致或查询失败时单列待核项。若获准升级，记录原版本和安装渠道，空闲时按原渠道固定目标版本，验证实际入口、状态与一项代表性任务。由原管理工具单独更新外部技能。回退时恢复上一版程序和匹配的说明。仅检查时不安装、不改客户端配置。

## 测量与改进

先选一个可以重复的任务，明确结果和不该变化的对象。分开测首次连接、命令启动、读取界面、等待应用、执行及复验。用相同窗口、输入、初始状态和缓存条件交替复测，列出耗时分布、失败和错选。只有调用耗时变短时，结论限于该环节。

- 已知目标时先试 `find`。大窗口可先看 `snapshot --skeleton` 再用 `--root` 看局部。比较输出大小和实测时间。返回更少的文字并不保证底层少遍历。界面变化后重新获取受影响的引用，多个同名窗口先查对应实例。
- 步骤固定、无需中途判断时才用 `batch`。逐项检查 `ok`、执行状态和未开始项。批处理不会自动撤销前面成功的动作。后一步需要使用前一步新建的引用时分开执行。能用明确状态判断完成时，用有期限的等待，保留超时证据。
- 操作可能已送达时先查结果。结合当前版本的 `disposition` 判断能否重试，避免二次提交或反向切换。前台输入、截图、剪贴板及跨权限操作仍受用户授权约束。验证目标程序的副作用，例如核对导出文件及未选对象。后台状态检查无法证明实际控件可用。

## 可选检查脚本

[check_desktop.py](scripts/check_desktop.py) 使用 Python 3.11+ 标准库。传入已确认来源的原生 EXE 绝对路径。以下示例适用于 Windows x64 的 npm 全局安装，在技能目录中执行。先对照实际启动脚本确认路径。

```powershell
$exe = Join-Path (npm prefix -g) 'node_modules\agent-desktop\bin\agent-desktop-win32-x64.exe'
python -B scripts/check_desktop.py --exe $exe
python -B scripts/check_desktop.py --exe $exe --online
python -B scripts/check_desktop.py --exe $exe --bench 12
```

默认检查版本和状态。`--online` 只查询 npm 与 GitHub 的公开发布信息，不上传本机结果。GitHub API 限流时再核对官方发布页的稳定标签，实际来源见 `github_source`。`--bench` 预热后交替执行同一组只读查询，对照逐条与批量的每一项数据。它不操作应用，也不衡量真实任务耗时。退出码 0 表示所选检查完成，是否有新版看 `update`。退出码 2 表示存在失败或无法验证的项目。

上游资料见 [安装说明](https://github.com/vercel-labs/agent-desktop/blob/v1.4.1/apps/docs/content/docs/installation.mdx)、[Windows 指南](https://github.com/vercel-labs/agent-desktop/blob/v1.4.1/skills/agent-desktop-windows/SKILL.md) 和 [批处理语义](https://github.com/vercel-labs/agent-desktop/blob/v1.4.1/apps/docs/content/docs/guides/batch.mdx)。操作参数以当前程序的帮助和内置指南为准。
