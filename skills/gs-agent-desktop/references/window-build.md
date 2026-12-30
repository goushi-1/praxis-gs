# Windows x64 原生窗口快照与后台控件操作

## 随包版本

CC Switch 安装整个技能目录。对 Windows x64 Python 3.11+，直接使用[默认入口](../SKILL.md)或 `NativeControls()`。首次打开适配器时，以脚本自身位置为基准查找 [gs_agent_window.dll](../bin/windows-x64/gs_agent_window.dll)，验证文件 SHA-256 及 ABI 7，不搜索当前工作目录或 PATH，不接受外部环境指定 DLL。升级时更新整个技能，并关闭仍持有旧库的脚本进程。安装本身不执行 DLL。

| 项目 | 内容 |
| --- | --- |
| 文件 | `bin/windows-x64/gs_agent_window.dll`，5,657,088 字节，Windows x64，未签名 |
| SHA-256 | `f47e67c6c8b9c1eaee05f16bbf59a5a3a1a309d337c1da169a4cf3c9e8e2e8ca` |
| 快照补丁 SHA-256 | `48d90d5959d89a4975f18d69212e47843e8af4894706fb8209c91c28f7dd7b97` |
| 控件补丁 SHA-256 | `e63c76dc0e48f7e0debf9420412b1c2fa9b95eba8f4282705d7e1e583a0c2a28` |
| 基线 | Vercel agent-desktop 1.4.1，Rust 1.89.0 MSVC，`release-ffi` |
| 许可和修改 | [Apache 2.0](../bin/windows-x64/LICENSE) · [修改与依赖声明](../bin/windows-x64/THIRD-PARTY-NOTICES.txt) · [Rust 标准库声明](../bin/windows-x64/COPYRIGHT-library.html) |

这是 Praxis GS 基于上游的独立构建。只从可信仓库安装。摘要可发现文件缺失、损坏或脚本与库版本不一致。若脚本和库同时被替换，单靠随包摘要无法证明来源。系统策略拒绝加载、运行库缺失或平台不支持时应报告错误。不要关闭保护、忽略校验或重放已派发的操作。

## 能力边界

[上游 v1.4.1 快照入口](https://github.com/vercel-labs/agent-desktop/blob/e00ed7ab4b53e5dbbe2a01600783b33ca97fbd29/crates/ffi/src/commands/snapshot.rs#L98-L110) 在构造 `SnapshotArgs` 时将 `window_id` 固定为空。[本地补丁](../scripts/window_snapshot.patch) 给同一实现增加一个独立的 Windows 导出，原有 `ad_snapshot` 和 ABI 7 的签名保持不变。

```c
AdResult ad_gs_snapshot_window_v1(const struct AdAdapter *adapter, uint32_t hwnd, char **out);
```

传入非零 HWND。扩展以 `w-<十进制 HWND>` 调用上游窗口快照，深度 10，紧凑模式，仅交互控件。沿用原有快照命名空间和引用持久化，返回完整的命令响应。失败时也要用同一库的 `ad_free_string` 释放非空输出。Python 接口已负责释放、线程归属检查和响应校验。

每次请求只接受一个目标。脚本在取快照前后检查进程号，核对应用名、窗口、完整性和控件唯一性。[控件补丁](../scripts/inactive_controls.patch) 为固定摘要的随包库增加以下入口。原有 ABI 7 导出保持不变。

```c
AdResult ad_gs_execute_control_v1(const struct AdAdapter *adapter, const char *ref_id,
    const struct AdAction *action, uint32_t hwnd, uint32_t pid, char **out);
AdResult ad_gs_set_mixed_v1(const struct AdAdapter *adapter, const char *ref_id,
    uint32_t hwnd, uint32_t pid, char **out);
```

只接受带快照标识的引用、非零窗口 ID 与进程号，通用动作入口仅接受点击、勾选和取消勾选。`mixed` 使用独立入口明确设置自动三态框为混合状态，不循环切换。沿用上游按引用执行的目标解析、可操作性检查、交互锁和超时。窗口与引用来源不符时拒绝，不自动滚动寻找不可见控件。输出的释放方式与快照相同。

每次遍历重新判断根元素。UI Automation 报告框架为 `Win32`、根窗口有原生句柄、根窗口和首个子窗口都属于提供该元素的进程时，使用上游已有的批量请求按元素读取本次遍历需要的属性。无需维护应用名、标题或窗口类清单。没有子窗口、信息不足、进程不符或其他框架时沿用上游的提供程序判断。

属性不会跨请求复用。读取策略不授予操作权限，目标复核、交互锁、后台送达和勾选后验证保持原样。混合框架的窗口可能只对部分控件获益。遇到读取异常先停止并核对当前状态，再决定后续使用哪一种构建。

### 后台操作的限制

在含原生子窗口的界面上，上游动作有时会使非活动窗口短暂进入前台。随包 DLL 在派发时读取[线程状态](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-getguithreadinfo)。线程内另一个顶层窗口活动时拒绝。目标在线程内活动时，普通控件保留上游路径，三态框、同编号按钮和自绘按钮仍需额外验证。没有原生子窗口时不支持 `mixed`。

下表适用于目标线程没有活动窗口和键盘焦点的情形，以及上述需要额外验证的按钮。要求目标窗口在系统后台、未最小化、无捕获或菜单交互，控件同进程实例、同线程、可见且启用。通常只接受直接子控件。对名称可验证的特殊按钮，允许属性页多一层直属的 `#32770` 子对话框，外层也须为 `#32770`。每次通知前重查父子关系、控件句柄、编号、样式和同编号的兄弟控件。

| 控件 | 派发和核对方式 |
| --- | --- |
| 普通、默认或可验证的自绘按钮 | 自绘按钮要求原生 `Button`、[BS_OWNERDRAW 样式](https://learn.microsoft.com/en-us/windows/win32/controls/button-styles)及可核实的名称。只向直接父窗口发送一次 [BN_CLICKED](https://learn.microsoft.com/en-us/windows/win32/controls/bn-clicked)。返回 `verify_effect` 后独立核对应用结果。 |
| 手动或自动二态复选框 | 比对 UI Automation 与原生状态。手动型由父窗口处理通知，自动型先用 [BM_SETCHECK](https://learn.microsoft.com/en-us/windows/win32/controls/bm-setcheck) 设置状态再通知。双重读回一致才报告 `state_verified`。 |
| 自动或手动三态框 | 区分未选、选中、混合。`BS_AUTO3STATE` 支持 `check`、`uncheck` 和 `mixed`。`BS_3STATE` 只支持前两项，由应用处理一次通知。两种读回须一致，已处于目标状态时不发通知。 |
| 同一父窗口下编号重复的按钮 | 需快照、实时可访问名称和原生标题能唯一确定同一个 `Button`，并核实同编号的其他按钮。`BN_CLICKED` 以子窗口句柄作为 `lParam`，不按编号猜测目标。应用可能只使用编号，因此还要核对相邻控件和实际效果。 |
| 垂直滚动条行箭头 | 沿 UI Automation 父链确认标准滚动条，向直接父窗口发送一次 [WM_VSCROLL](https://learn.microsoft.com/en-us/windows/win32/controls/wm-vscroll)。独立核对滚动位置。 |

不切前台、不移动鼠标、不模拟按键。应用处理通知时仍可能主动弹窗或激活，操作期间要监测前台事件。未知、超时或部分完成均先核对实际结果，不回滚或再点一次。禁用、身份不明、编号和名称均相同、无法验证的嵌套和纯画布绘制区域不走该路径。其他摘要的自建库、官方 DLL 和批处理脚本沿用 Python 的保守检查。

## 可选构建

需要 Git、带 Windows SDK 的 MSVC x64 构建工具和 Rust 1.89.0 MSVC 工具链。以下 PowerShell 示例从技能根目录开始，在可信的独立空目录中构建。先将 `$buildRoot` 设为这个目录的绝对路径。在新 PowerShell 会话中执行，环境变量只对当前会话有效。首次构建可能需要联网下载锁定依赖。

```powershell
$ErrorActionPreference = 'Stop'
$patch = (Resolve-Path -LiteralPath '.\scripts\window_snapshot.patch').Path
$controls = (Resolve-Path -LiteralPath '.\scripts\inactive_controls.patch').Path
if ((Get-FileHash -LiteralPath $controls).Hash -ne 'E63C76DC0E48F7E0DEBF9420412B1C2FA9B95EBA8F4282705D7E1E583A0C2A28') { throw 'Unexpected control patch' }
$src = Join-Path $buildRoot 'agent-desktop'
if (Test-Path -LiteralPath $src) { throw 'Use a fresh build directory' }
git -c core.autocrlf=false clone --depth 1 --branch v1.4.1 --single-branch https://github.com/vercel-labs/agent-desktop.git $src
if ($LASTEXITCODE -or (git -C $src rev-parse HEAD) -cne 'e00ed7ab4b53e5dbbe2a01600783b33ca97fbd29') { throw 'Wrong source' }
if (@(git -C $src status --porcelain --ignored).Count) { throw 'Expected a clean checkout' }
git -C $src apply --check $patch
if ($LASTEXITCODE) { throw 'Cannot apply patch' }
git -C $src apply $patch
if ($LASTEXITCODE) { throw 'Patch failed' }
git -C $src apply --check $controls
if ($LASTEXITCODE) { throw 'Cannot apply control patch' }
git -C $src apply $controls
if ($LASTEXITCODE) { throw 'Control patch failed' }
$source = Join-Path $src 'crates\ffi\src\commands\snapshot.rs'
if ((Get-FileHash -LiteralPath $source -Algorithm SHA256).Hash -ne '1DC8B80D453672F342FF5158987CD3DB3BE57074E3589F21F79DAC69DB868E30') { throw 'Unexpected snapshot source' }
$cache = Join-Path $src 'crates\windows\src\tree\walk\cache.rs'
if ((Get-FileHash -LiteralPath $cache -Algorithm SHA256).Hash -ne 'A6A143D8189AD399327CEBE249E1286287EE63BA3DFC77F43E81EF270D0A293A') { throw 'Unexpected cache policy' }
$env:CARGO_TARGET_DIR = Join-Path $buildRoot 'target'
$env:CARGO_PROFILE_RELEASE_FFI_OPT_LEVEL = '3'
$env:CARGO_PROFILE_RELEASE_FFI_LTO = 'false'
$env:CARGO_PROFILE_RELEASE_FFI_CODEGEN_UNITS = '8'
$env:CARGO_HOME = Join-Path $buildRoot 'cargo'
$env:CARGO_ENCODED_RUSTFLAGS = @("--remap-path-prefix=$buildRoot=/build", "--remap-path-prefix=$env:USERPROFILE=/user", '-Clink-arg=/Brepro') -join [char]31
Push-Location -LiteralPath $src
try {
    cargo +1.89.0 build --locked --profile release-ffi -p agent-desktop-ffi --target x86_64-pc-windows-msvc
    if ($LASTEXITCODE) { throw 'Build failed' }
} finally {
    Pop-Location
}
$built = Join-Path $env:CARGO_TARGET_DIR 'x86_64-pc-windows-msvc\release-ffi\agent_desktop_ffi.dll'
$output = Join-Path $buildRoot 'gs_window_ffi.dll'
[IO.File]::Copy($built, $output, $false)
Get-FileHash -LiteralPath $output -Algorithm SHA256
```

使用 `release-ffi` 保留上游的 Rust 异常捕获边界。随包版本在独立目录中使用锁文件离线构建，并映射构建路径。工具链、依赖或系统差异可能改变输出摘要。另行构建时独立审核和记录哈希，不要覆盖官方 DLL 或用待加载文件生成自己的校验值。上游源码与许可见 [agent-desktop](https://github.com/vercel-labs/agent-desktop/blob/v1.4.1/LICENSE)。

维护随包版本时，同步更新 DLL、脚本固定摘要、此页和许可材料。检查 `cargo tree --locked --target x86_64-pc-windows-msvc -p agent-desktop-ffi --edges normal` 的变动及 Rust 工具链版权文件。对安装后的真实副本复测加载、快照、动作和后台焦点。

## 另行构建时的调用

从技能的 `scripts` 目录导入。调用者提供可信 DLL 的绝对路径、事先记录的哈希和已确认的目标。示例只预检，不执行写入。

```python
from native_controls import NativeControls

with NativeControls.from_window_build(dll_path, sha256=pinned_sha256) as desktop:
    for window_id, pid in confirmed_windows:
        result = desktop.single(window_id, app_name, "check", label, expected_pid=pid)
        if "error" in result:
            raise RuntimeError(result)
```

多窗口时仍逐个调用。确需执行且已有授权时再传 `apply=True`。预检与实际执行各取一次新快照。点击返回 `verify_effect` 时独立核对实际效果。需要会话、追踪或硬超时隔离时使用官方 CLI。

## 本版实测

同一台 Windows x64 电脑，原版为未修改的 agent-desktop 1.4.1 Windows EXE。每次启动两个进程，分别按窗口 ID 取得新快照和按完整引用执行一个后台动作。随包 DLL 使用本页列出的 SHA-256，在同一 Python 进程内复用已初始化的适配器。比较整条调用路径，包含新快照、动作及上游交互锁。未计入应用启动、适配器初始化、预热或外部读回时间。

### 真实软件对照

每项都开两个同名窗口交替操作。7-Zip 和字符映射表跑两轮，第二轮对调版本顺序。Windows 文件属性使用系统的 `SHMultiFileProperties`，每个属性页选择两个只读标志不同的临时文件。两版从相同状态执行勾选和取消勾选，另行恢复混合状态。最后取消属性页，核实文件属性未提交。

| 后台操作 | 原版中位数 | 随包中位数 | 耗时降幅 | 原版 P95 | 随包 P95 | 原版正确 | 随包正确 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 7-Zip 切换压缩共享文件 | 1613.9 | 584.9 | 63.8% | 1979.5 | 608.8 | 24/24 | 24/24 |
| 字符映射表点击滚动箭头 | 890.8 | 473.3 | 46.9% | 1026.2 | 516.1 | 24/24 | 24/24 |
| 字符映射表切换高级查看 | 947.9 | 428.0 | 54.8% | 1035.1 | 470.8 | 24/24 | 24/24 |
| Windows 文件属性的只读三态框 | 822.4 | 433.5 | 47.3% | 900.1 | 452.7 | 12/12 | 12/12 |

单位为毫秒。P95 取排序后第 ⌈0.95 × 样本数⌉ 个值，降幅按未取整的中位数计算。两版均为 84/84，随包版在 84 组配对中均较快。逐次独立核对状态或滚动位置、相邻控件和另一窗口。结果包括进程启动方式和适配器复用带来的差异，不能单独归因于本次补丁。

应用启动时可能进入前台。准备阶段的辅助程序在计时前解除临时保护并退出。一次 7-Zip 准备过程未确认解锁，未派发操作，重新准备后完成该轮。完成的对照中，前台事件和 15,205 次轮询（含预热及组间状态恢复）均未检测到目标进入前台。

### 非活动窗口与控件专项

- 在两个线程均无活动窗口的系统属性页上，随包 DLL 另行执行 16 次，全部正确，中位数 441.0 毫秒。监测到 0 次目标激活。此前一次补测在第 3 次操作前后发现系统前台句柄变化，状态读回正确且未记录到目标激活，但无法确认变化原因，已停止该轮并单独记录。
- 同进程同名的两个 Win32 测试窗口实际处理绘制和通知。18 次状态变化或点击、2 次同状态请求和 6 次预期拒绝均符合预期，未观察到目标激活或误操作另一窗口。此项覆盖手动和自动三态框、同编号不同名按钮、自绘按钮、同编号同名冲突以及不支持的混合态请求。重复编号和自绘按钮的结果来自测试窗口，尚未在第三方应用中验证。

### 可选的 Windows 回归测试

在仓库根目录、可交互的 Windows x64 桌面上运行。使用系统的 .NET Framework 4.x C# 编译器在临时目录构建两个同进程、同名的测试窗口。测试检查通知次数、相邻窗口、勾选状态和窗口激活消息，覆盖三态框、同编号不同名按钮及实际自绘的按钮，同时检查歧义目标和不支持的混合态请求会被拒绝。默认测试发现会跳过这项实机测试。

```powershell
$previous = $env:GS_DESKTOP_LIVE_TEST
$env:GS_DESKTOP_LIVE_TEST = '1'
try {
    python -B -m unittest -v test_native_controls.InactiveWindowTests
} finally {
    [Environment]::SetEnvironmentVariable('GS_DESKTOP_LIVE_TEST', $previous, 'Process')
}
```
