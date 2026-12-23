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

## 使用 CC Switch 管理多个客户端

在 CC Switch 的 Skills → 仓库管理中添加 `https://github.com/goushi-1/worldcraft`，分支选 `main`。从「仓库」找到 worldcraft，在「安装到」选择需要的应用。核对「已安装」里的来源为 `goushi-1/worldcraft`。后续使用「检查更新」并只更新造境，保留既有应用开关。每台电脑分别检查。CC Switch 不会执行仓库根目录的安装脚本。

来源显示「本地」时，单独添加仓库不会改变已有条目的来源。先备份主副本和各客户端的差异，核对仓库版本，处理同名冲突后再从仓库安装。不要从旧主副本直接重新同步。更新前保留本地编辑，CC Switch 的更新操作可能覆盖它们。

已有仓库检出时可运行以下命令。审计只读，MCP 安装与更新仅适用于 Windows。使用真实安装路径。无需 MCP 时可跳过连接器步骤。

```powershell
# 比较本机源码、常规主目录、Codex 与发现的客户端文件
py -3.13 worldcraft.py audit
# 用 GitHub main 对应提交的归档逐文件核对，需 Git 和网络
py -3.13 worldcraft.py audit --online
# 仅配置 Codex 连接器及所选 Blender MCP，不写 Skill
py -3.13 worldcraft.py mcp-only --blender "C:\Apps\Blender\blender.exe" --ue "C:\Apps\UE_5.8"
# 快进更新本地源码并仅部署连接器，等同于拉取后执行 install --cc-switch
py -3.13 worldcraft.py update --cc-switch --ue "C:\Apps\UE_5.8"
```

审计按 SHA-256 比较，换行、额外文件和缺件都会报告。自定义位置用 `--cc-root` 指定主副本的 worldcraft 目录，用可重复的 `--agent-dir` 指定额外或应当存在的客户端 worldcraft 目录。未发现的可选客户端不会自动判为缺件。文件一致仅证明内容匹配，注册来源、启用状态与实际加载需在 CC Switch 和对应应用中另验。工具不会直接修改 CC Switch 数据库。

检测到默认的 CC Switch 或通用目录下已有造境、或 Codex 技能目录被重定向时，独立安装会停止。自定义存储路径请明确使用 `mcp-only` 或 `--cc-switch`。连接器仍会按原有规则维护 Codex 的 MCP 注册和受管清单。要在其他应用中使用 MCP，在 CC Switch 的 MCP 面板按本机路径单独检查、导入并启用，确保每个条目只有一个配置来源。

## 开发与发布

在独立 Git 工作区编辑 `skills/worldcraft/`，不要直接编辑 CC Switch 主目录或客户端副本。检查测试与差异后，按授权发布到 GitHub，再由每台电脑的 CC Switch 拉取。只改仓库根目录的脚本和文档不会让 Skill 显示可更新。跨设备请重新识别宿主路径与权限，勿复制个人配置或登录信息。

## 独立安装（未使用 CC Switch 托管时）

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

## 独立安装的更新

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
