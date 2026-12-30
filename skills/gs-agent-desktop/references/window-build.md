# Windows x64 原生窗口快照与后台控件操作

## 随包版本

CC Switch 安装整个技能目录。对 Windows x64 Python 3.11+，直接使用[默认入口](../SKILL.md)或 `NativeControls()`。首次打开适配器时，以脚本自身位置为基准查找 [gs_agent_window.dll](../bin/windows-x64/gs_agent_window.dll)，验证文件 SHA-256 及 ABI 7，不搜索当前工作目录或 PATH，不接受外部环境指定 DLL。升级时更新整个技能，并关闭仍持有旧库的脚本进程。安装本身不执行 DLL。

| 项目 | 内容 |
| --- | --- |
| 文件 | `bin/windows-x64/gs_agent_window.dll`，5,652,992 字节，Windows x64，未签名 |
| SHA-256 | `a882636b981ac188421a5c93f7d8388197a6d0d0e6ed7444330c1cfc40bde15f` |
| 快照补丁 SHA-256 | `48d90d5959d89a4975f18d69212e47843e8af4894706fb8209c91c28f7dd7b97` |
| 控件补丁 SHA-256 | `12c54ac7bb510db621203484bd99c160d355f1326a7e6b57202370c58ab1e3b7` |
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
```

只接受带快照标识的引用、非零窗口 ID 与进程号，动作限定为点击、勾选和取消勾选。沿用上游按引用执行的目标解析、可操作性检查、交互锁和超时。窗口与引用来源不符时拒绝，不自动滚动寻找不可见控件。输出的释放方式与快照相同。

每次遍历重新判断根元素。UI Automation 报告框架为 `Win32`、根窗口有原生句柄、根窗口和首个子窗口都属于提供该元素的进程时，使用上游已有的批量请求按元素读取本次遍历需要的属性。无需维护应用名、标题或窗口类清单。没有子窗口、信息不足、进程不符或其他框架时沿用上游的提供程序判断。

属性不会跨请求复用。读取策略不授予操作权限，目标复核、交互锁、后台送达和勾选后验证保持原样。混合框架的窗口可能只对部分控件获益。遇到读取异常先停止并核对当前状态，再决定后续使用哪一种构建。

### 后台操作的限制

在含原生子窗口的界面上，上游动作有时会使非活动窗口短暂进入前台。随包 DLL 在派发时读取[线程状态](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-getguithreadinfo)。目标为该线程的活动窗口，或没有原生子窗口时，继续走上游后台路径。另一个顶层窗口在线程内活动时仍拒绝。

线程没有活动窗口、键盘焦点、捕获或菜单交互时，才检查以下例外。必须是同进程实例、同线程、可见且启用的直接子控件，窗口未最小化，控件编号唯一且能定位回同一句柄。每次通知前重新检查。未按软件名、标题或语言放行。

| 控件 | 派发和核对方式 |
| --- | --- |
| 普通或默认按钮 | 只向直接父窗口发送一次 [BN_CLICKED](https://learn.microsoft.com/en-us/windows/win32/controls/bn-clicked)。返回 `verify_effect` 后独立核对应用结果。 |
| 手动或自动二态复选框 | 比对 UI Automation 与原生状态。手动型由父窗口处理通知，自动型先用 [BM_SETCHECK](https://learn.microsoft.com/en-us/windows/win32/controls/bm-setcheck) 设置状态再通知。双重读回一致才报告 `state_verified`。 |
| 垂直滚动条行箭头 | 沿 UI Automation 父链确认标准滚动条，向直接父窗口发送一次 [WM_VSCROLL](https://learn.microsoft.com/en-us/windows/win32/controls/wm-vscroll)。独立核对滚动位置。 |

不切前台、不移动鼠标、不模拟按键。应用处理通知时仍可能主动弹窗或激活，操作期间要监测前台事件。未知、超时或部分完成均先核对实际结果，不回滚或再点一次。禁用、三态、嵌套或自绘控件不在例外范围内。其他摘要的自建库、官方 DLL 和批处理脚本沿用 Python 的保守检查。

## 可选构建

需要 Git、带 Windows SDK 的 MSVC x64 构建工具和 Rust 1.89.0 MSVC 工具链。以下 PowerShell 示例从技能根目录开始，在可信的独立空目录中构建。先将 `$buildRoot` 设为这个目录的绝对路径。在新 PowerShell 会话中执行，环境变量只对当前会话有效。首次构建可能需要联网下载锁定依赖。

```powershell
$ErrorActionPreference = 'Stop'
$patch = (Resolve-Path -LiteralPath '.\scripts\window_snapshot.patch').Path
$controls = (Resolve-Path -LiteralPath '.\scripts\inactive_controls.patch').Path
if ((Get-FileHash -LiteralPath $controls).Hash -ne '12C54AC7BB510DB621203484BD99C160D355F1326A7E6B57202370C58AB1E3B7') { throw 'Unexpected control patch' }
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

### 常规后台操作

每款软件开两个同名窗口，交替操作。准备阶段的辅助窗口在计时前解除临时前台保护并退出。操作时两个目标均为各自线程内的活动窗口，系统前台另有窗口。两轮对调顺序，各项每版共 24 次，包含两个方向。单位为毫秒，降幅按中位数计算，P95 取从小到大第 23 个样本。

| 后台操作 | 原版中位数 | 随包中位数 | 耗时降幅 | 原版 P95 | 随包 P95 | 原版正确 | 随包正确 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 字符映射表点击滚动箭头 | 888.3 | 463.7 | 47.8% | 938.5 | 486.6 | 24/24 | 24/24 |
| 字符映射表切换高级查看 | 944.1 | 427.8 | 54.7% | 1099.2 | 452.9 | 24/24 | 24/24 |
| 7-Zip 切换压缩共享文件 | 1620.0 | 584.6 | 63.9% | 1770.2 | 634.5 | 24/24 | 24/24 |

两版均为 72/72。逐次独立读取滚动位置、勾选状态、展开高度、邻近控件和另一窗口。72 组同目标配对中随包调用均较快。应用启动时记录到目标进入前台。配对操作及预热期间，系统前台事件和 13,867 次轮询均未发现目标进入前台，未观察到剪贴板变化。

### 旧版会拒绝的非活动窗口

另开两组同名窗口，将独立测试窗口留在前台。目标线程自然失去活动窗口和键盘焦点。每次先核对旧版随包入口（摘要以 `029cc89e` 开头）明确拒绝、未派发且状态未变，再用本版执行相同请求。正式操作中旧版拒绝 36 次，本版 36/36 正确。

| 操作 | 本版中位数（毫秒） | 正确次数 |
| --- | ---: | ---: |
| 字符映射表点击滚动箭头 | 466.1 | 12/12 |
| 字符映射表切换高级查看 | 432.2 | 12/12 |
| 7-Zip 切换压缩共享文件 | 598.2 | 12/12 |

这组测试的前台事件和 2,983 次轮询未发现目标进入前台。另一次非活动窗口对照中，官方 EXE 首次预热勾选 7-Zip 时状态正确，但出现一次目标前台事件。操作前后的前台句柄相同，单靠前后对比会漏报。当场停止这组对照，未将其混入常规计时。以上数据仅覆盖本机测试的控件，应用仍可能自行激活或打开新窗口。

### 可选的 Windows 回归测试

在仓库根目录、可交互的 Windows x64 桌面上运行。使用系统的 .NET Framework 4.x C# 编译器在临时目录构建两个同进程、同名的测试窗口。测试检查通知次数、相邻窗口、勾选状态和窗口激活消息，还会检查重复编号和三态框会被拒绝。默认测试发现会跳过这项实机测试。

```powershell
$previous = $env:GS_DESKTOP_LIVE_TEST
$env:GS_DESKTOP_LIVE_TEST = '1'
try {
    python -B -m unittest -v test_native_controls.InactiveWindowTests
} finally {
    [Environment]::SetEnvironmentVariable('GS_DESKTOP_LIVE_TEST', $previous, 'Process')
}
```
