# Windows x64 原生窗口快照扩展

适用于可信 Python 3.11+ x64 进程连续操作已确认的窗口。只需要官方二进制时，沿用 [官方 DLL 与 EXE 的组合](../SKILL.md)。不要覆盖官方 DLL 或注册全局服务。

## 能力边界

[上游 v1.4.1 快照入口](https://github.com/vercel-labs/agent-desktop/blob/e00ed7ab4b53e5dbbe2a01600783b33ca97fbd29/crates/ffi/src/commands/snapshot.rs#L98-L110) 在构造 `SnapshotArgs` 时将 `window_id` 固定为空。[本地补丁](../scripts/window_snapshot.patch) 给同一实现增加一个独立的 Windows 导出，原有 `ad_snapshot` 和 ABI 7 的签名保持不变。

```c
AdResult ad_gs_snapshot_window_v1(const struct AdAdapter *adapter, uint32_t hwnd, char **out);
```

传入非零 HWND。扩展以 `w-<十进制 HWND>` 调用上游窗口快照，深度 10，紧凑模式，仅交互控件。沿用原有快照命名空间和引用持久化，返回完整的命令响应。失败时也要用同一库的 `ad_free_string` 释放非空输出。Python 接口已负责释放、线程归属检查和响应校验。

每次请求只接受一个目标。脚本在取快照前后检查进程号，核对应用名、窗口、完整性和控件唯一性。实际写入仍由 `ad_execute_by_ref` 以后台策略执行。不缓存上次窗口的控件引用，不重发未知结果。应用仍可能自行激活，窗口关闭、重建、文档变化或出现弹窗后先重新确认。

在原生选窗构建中，Windows 控件树的每次遍历还会检查根元素。只有进程名为 `7zG.exe` 且根窗口类为 `#32770` 时，才优先使用上游已有的 UI Automation 批量属性读取。仍向每个元素请求原定属性集，每次观察重新获取，勾选后执行原有的状态验证。其他进程、其他窗口类或无法确认时沿用上游选择。该策略只改变读取方式，窗口归属、权限和交互检查保持原样。本机实测范围为 7-Zip 26.06 的添加到压缩包对话框。

## 可选构建

需要 Git、带 Windows SDK 的 MSVC x64 构建工具和 Rust 1.89.0 MSVC 工具链。以下 PowerShell 示例从技能根目录开始，在可信的独立空目录中构建。先将 `$buildRoot` 设为这个目录的绝对路径。在新 PowerShell 会话中执行，环境变量只对当前会话有效。首次构建可能需要联网下载锁定依赖。

```powershell
$ErrorActionPreference = 'Stop'
$patch = (Resolve-Path -LiteralPath '.\scripts\window_snapshot.patch').Path
$src = Join-Path $buildRoot 'agent-desktop'
if (Test-Path -LiteralPath $src) { throw 'Use a fresh build directory' }
git -c core.autocrlf=false clone --depth 1 --branch v1.4.1 --single-branch https://github.com/vercel-labs/agent-desktop.git $src
if ($LASTEXITCODE -or (git -C $src rev-parse HEAD) -cne 'e00ed7ab4b53e5dbbe2a01600783b33ca97fbd29') { throw 'Wrong source' }
if (@(git -C $src status --porcelain --ignored).Count) { throw 'Expected a clean checkout' }
git -C $src apply --check $patch
if ($LASTEXITCODE) { throw 'Cannot apply patch' }
git -C $src apply $patch
if ($LASTEXITCODE) { throw 'Patch failed' }
$source = Join-Path $src 'crates\ffi\src\commands\snapshot.rs'
if ((Get-FileHash -LiteralPath $source -Algorithm SHA256).Hash -ne '1DC8B80D453672F342FF5158987CD3DB3BE57074E3589F21F79DAC69DB868E30') { throw 'Unexpected snapshot source' }
$cache = Join-Path $src 'crates\windows\src\tree\walk\cache.rs'
if ((Get-FileHash -LiteralPath $cache -Algorithm SHA256).Hash -ne '3675F8F7EE676FC68734C17FA8778EB292AE6FB04440514D9E727E5A8991646C') { throw 'Unexpected cache policy' }
$env:CARGO_TARGET_DIR = Join-Path $buildRoot 'target'
$env:CARGO_PROFILE_RELEASE_FFI_OPT_LEVEL = '3'
$env:CARGO_PROFILE_RELEASE_FFI_LTO = 'false'
$env:CARGO_PROFILE_RELEASE_FFI_CODEGEN_UNITS = '8'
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

使用 `release-ffi` 保留上游的 Rust 异常捕获边界。该构建只用于本机验证，技能不分发 DLL。将自己已审核构建的哈希单独记录在可信配置中。构建目录、工具链或依赖变化后，输出摘要可能不同。不要把来历不明的 DLL 与其自带摘要当作可信构建，也不要在加载时直接从待加载文件生成预期值。上游源码与许可见 [agent-desktop](https://github.com/vercel-labs/agent-desktop/blob/v1.4.1/LICENSE)。

## 使用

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

## 比较性能

和同版本官方 EXE 快照加 DLL 执行的路径做交替对照，保持应用、窗口数量、动作方向和初始状态一致。分开统计快照、动作、独立回读、P50、P95 及中位绝对偏差。7-Zip 可在两个可取消的临时压缩对话框交替切换“Compress shared files”，同时回读另一窗口和邻近选项。不要提交压缩任务。启动期间的前台事件与操作期间的前台事件分开统计。
