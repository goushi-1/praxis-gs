# 造境 · Worldcraft

面向 Codex 的写实 3D 环境制作 Skill，附 Windows 版 Blender MCP 安装入口和 Unreal Engine 原生 MCP 按需连接器。可以从一个材质、建筑节点、一束光或整个世界开始。创作者决定题材、场所、尺度、风格和制作过程。

## 制作方式

可以指定 Blender 直接制作、Blender + UE 联合制作，或独立使用 Three.js。没有指定时优先沿用现有项目，根据目标交付物选择。程序纹理和着色算法可在三条路线中按需使用。

## 用法

在 Codex 中调用 `$worldcraft`。也可以在识别到相关环境制作需求时由 Codex 自动选择。

- `$worldcraft 保持这个空间的洁净和冷白色调，查清为什么金属看起来像塑料。先给诊断，不修改。`
- `$worldcraft 这是一个没有大气的低重力环境。在 Blender 里按已有模型验证接触、散布和尺度，保留可编辑控制。`
- `$worldcraft 在 UE 中检查这段移动视角的高光闪烁，区分材质、反射和采样原因。`
- `$worldcraft 用 Blender 制作可编辑的模块化展厅，在 UE 中检查移动视角下的反射和接缝。`
- `$worldcraft 仅用 Three.js 生成可在浏览器中自由探索的空间。提供可重复的随机种子，并检查窄屏画幅与材质细节。`

[Skill 入口](skills/worldcraft/SKILL.md) · [现场制作](skills/worldcraft/references/live.md) · [尺度与表面](skills/worldcraft/references/form.md) · [环境分布与光](skills/worldcraft/references/fields.md) · [镜头与交付](skills/worldcraft/references/view.md)

[Three.js 制作与验收](skills/worldcraft/references/threejs.md) · [着色器迁移](skills/worldcraft/references/shaders.md)

## 安装

仅安装 Skill 需要 Python 3.11 或更新版本。完整连接环境面向 Windows、Codex、Git、PowerShell、已安装的 Blender 与 UE 5.8。以下示例在 PowerShell 中执行，按本机实际位置修改软件路径。没有 py 命令时可改用 Python 解释器绝对路径。

```powershell
git clone https://github.com/goushi-1/worldcraft.git
Set-Location worldcraft
py -3.13 worldcraft.py install --blender "C:\Apps\Blender\blender.exe" --ue "C:\Apps\UE_5.8"
```

- Three.js 路线只需安装 Skill。按项目选用浏览器、Three.js 和构建工具，安装器不捆绑这些依赖。已有所需 MCP 的用户也可只更新 Skill。
- 只装技法可用 `py -3.13 worldcraft.py skill-only`，不会更改 MCP。Skill 位于 CODEX_HOME 下的 skills/worldcraft，默认使用用户目录下的 .codex。
- 完整安装复用已注册的 Blender MCP。新装指定 Blender 时，脚本从 [newo-ether/blender-mcp](https://github.com/newo-ether/blender-mcp) 克隆指定发布标签并执行其官方安装器，默认固定 v1.16.1。安装范围包括选定的 Blender 扩展、Python 服务和 Codex 注册，跳过 Claude 及上游 Skill。安装前检查上游来源和脚本。未指定 Blender 路径时只报告检测结果。已有服务时按输出检查相应 Blender 版本是否也有已启用的扩展。
- UE 连接器使用 Python 标准库。检查给定引擎目录中的 ModelContextProtocol、EditorToolset 和编辑器程序，注册用户级 unreal-mcp。不会下载引擎、分发 Epic 插件或修改项目描述文件。遇到缺失请在 Epic 官方安装渠道核对引擎组件。
- 保留其他服务配置。配置变更前在本机创建备份，避免公开分享这些文件。遇到自定义同名条目或本地修改时先核对差异。安装后重新加载 MCP 或开启新会话。第三方安装器和宿主插件受各自许可与权限约束。

## 运行与诊断

```powershell
py -3.13 worldcraft.py check --ue "C:\Apps\UE_5.8"
py -3.13 worldcraft.py launch --ue "C:\Apps\UE_5.8" --project "D:\Scenes\Scene.uproject"
```

只需运行正在读写的宿主。要编辑已有场景，先在对应软件载入目标文件。Blender 启用对应扩展和连接服务，再调用实例发现工具。UE 可用上面的 launch 为本次启动启用原生服务。已由其他流程开启同一项目时不要重复启动。MCP 能修改工程，只连接可信客户端和目标文件。

UE 连接器通过标准输入输出接入 Codex，按需连接 127.0.0.1 的 8000 端口。只接受本机回环上由 UnrealEditor 或 UnrealEditor-Cmd 监听的服务。编辑器关闭时连接器仍可加载，editor_status 会明确报告离线。UE 启动后再查 editor_status、list_toolsets 和 describe_toolset，确认目标世界后按实时参数调用 call_tool。连接中断时不自动重放写操作。检查进程名不能替代身份认证，仅限受信任的本机使用。

Blender 扩展文件存在不代表已经连接。UE 编辑器就绪不代表游戏世界已经运行。仅需学习技法、离线准备或查询上游版本时可以关闭两边软件。

## 更新

```powershell
# 查看本地版本、Blender MCP 最新稳定版与 Worldcraft 远程提交
py -3.13 worldcraft.py check --online --ue "C:\Apps\UE_5.8"

# 从官方 main 快进拉取造境及 UE 连接器，重装受管文件
py -3.13 worldcraft.py update --ue "C:\Apps\UE_5.8"

# 明确选择同时跟进 Blender MCP 最新稳定版，也可将 latest 换为指定 vX.Y.Z
py -3.13 worldcraft.py update --blender "C:\Apps\Blender\blender.exe" --blender-tag latest --ue "C:\Apps\UE_5.8"
```

更新命令会运行拉取后的安装代码。仅对可信仓库使用。先保存工作、关闭待升级宿主并阅读发布说明。更新要求干净的 main 分支与官方 HTTPS origin。Blender MCP 同版本时复用，更新前请核对各个 Blender 版本的扩展兼容性。UE 原生插件随 Epic 引擎更新，换版本后重新指定引擎路径并验证工具集。没有常驻更新进程，不会在制作过程中静默替换软件。

## 验证范围与回退

`py -3.13 -B -m unittest -v test_worldcraft` 使用临时目录和本地协议测试，无需运行两款软件。Windows 下实测过 UE 5.8.4 离屏空场景的离线、连接、列工具集、读取工具说明与退出，以及既有 Blender MCP 1.16.1 的实例发现。未覆盖所有编辑操作、全新机器安装或任意新版本的兼容性。

回退时关停相关客户端，按备份对照恢复对应 MCP 配置段，保留后续个人修改。Skill 与连接器可从原提交重新部署。不要把用户目录的配置、项目、素材或引擎二进制提交到此仓库。
