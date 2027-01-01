# Praxis GS

Praxis GS 是一个可按需安装的 Agent 技能库。每个 Skill 面向一类具体任务，单独提供制作方法、参考资料和验证步骤。

## 技能目录

在 Codex 中输入 `$gs-` 可查找本库技能。下表列出完整调用名。

| Skill | 调用 | 适用范围 |
| --- | --- | --- |
| [gs-Artifex](skills/gs-artifex/SKILL.md) | `$gs-artifex` | 跨媒介创作、工具选择、界面设计评审、画面诊断与交付检查 |
| [gs-Blender](skills/gs-blender/SKILL.md) | `$gs-blender` | 离线查询 Blender 手册与 Python API，按版本验证场景、节点、动画和插件 |
| [gs-Code to Video](skills/gs-code-to-video/SKILL.md) | `$gs-code-to-video` | 代码动画、分镜计时、音画同步、渲染与成片检查 |
| [gs-Lean Code](skills/gs-lean-code/SKILL.md) | `$gs-lean-code` | 代码骨架、命令行设计、精简实现、重构对照与验收 |
| [gs-Technique Study](skills/gs-technique-study/SKILL.md) | `$gs-technique-study` | 技术调研、案例拆解、技能评估、方案访谈与决策记录 |
| [gs-Scroll Story](skills/gs-scroll-story/SKILL.md) | `$gs-scroll-story` | 可逆滚动、跨镜定位、文案同步、阅读位置恢复与媒体降级 |
| [gs-agent desktop](skills/gs-agent-desktop/SKILL.md) | `$gs-agent-desktop` | Windows 多窗口后台操作、Electron 编辑、画布检查和保存验证 |

## gs-Blender

选择创作方法和跨软件交付可用 `gs-artifex`。查 Blender 的具体命令、参数与数据关系可单独安装 `gs-blender`。它包含按版本固定的离线资料，检索只需 Python 3.11+ 标准库。安装技能不会安装或更改 Blender、插件或 MCP。

- `$gs-blender 我只想给两个实例中的一个换材质，保留共享网格。核对材质槽和节点组，列出复开时的检查项。`
- `$gs-blender 核对这个版本的动作槽和关键帧写入方法，找出帧值不变的最小原因。`

[技能入口](skills/gs-blender/SKILL.md) · [实践记录](skills/gs-blender/references/practice.md) · [资料与许可](skills/gs-blender/references/sources.md) · [更新与复核](tools/blender-update.md)

## gs-agent desktop

在 CC Switch 从本仓库安装或更新 `gs-agent-desktop`，启用到目标客户端即可。Windows x64 上，技能用现有 Python 3.11+ x64 自动加载[随包优化库](skills/gs-agent-desktop/references/window-build.md)。自检、控件查询、分组和后台操作无需另装 Agent Desktop 或配置 DLL 路径。安装不会运行二进制文件，也不会替换系统程序或注册 MCP。

- `$gs-agent-desktop 列出 7-Zip 的压缩窗口，确认目标后在后台勾选“压缩共享文件”，检查另一个窗口未改变。`
- `$gs-agent-desktop 核对当前窗口和指定图源中的节点标签及分组，列出图源连线。只读检查。`
- `$gs-agent-desktop 只读列出同名窗口和画布候选，标记无法核实端点的关系，不发送输入。`
- `$gs-agent-desktop 界面上还有条目，查询却只看到 12 项。只读区分翻页、读取深度和加载状态。`

随包库来自 [Vercel agent-desktop 1.4.1](https://github.com/vercel-labs/agent-desktop/tree/v1.4.1) 和本仓库补丁，是未签名的独立构建。首次调用时核对 SHA-256 和 ABI。请从可信来源安装。后台操作、局部查询、原生批处理和[任务编排](skills/gs-agent-desktop/references/task-flow.md)可直接使用随包入口。[只读能力查询与分页](skills/gs-agent-desktop/references/read-only.md)支持精确窗口和进程实例核对。默认只读，写入需授权并显式启用。编辑器回读、应用版本与本地文件保存分开核实。

[技能入口与用法](skills/gs-agent-desktop/SKILL.md) · [随包自检](skills/gs-agent-desktop/scripts/check_desktop.py) · [后台控件操作](skills/gs-agent-desktop/scripts/background_controls.py)

## gs-Lean Code

根据调用方和保留能力精简实现。用负对照证明检查能发现目标错误，分别报告功能裁剪、同范围缩减和未验证项。可选的 Python 标准库脚本只比较已有 JSON 记录，不运行目标项目。

- `$gs-lean-code 精简这组配置读取函数，保留零值、空字符串和缺键时各自的行为，先证明测试能分辨它们。`
- `$gs-lean-code 只列这个模块的类和方法签名，标明装饰器、起止行和总行数，省略实现。`
- `$gs-lean-code 把项目里的导出脚本做成可组合的命令，先设计只读查询和预览，用临时数据验证同名对象不会误改。`

[技能入口](skills/gs-lean-code/SKILL.md) · [代码骨架](skills/gs-lean-code/references/outline.md) · [命令行设计与验收](skills/gs-lean-code/references/cli.md) · [行为对照与交付](skills/gs-lean-code/references/verification.md)

## gs-Technique Study

从可复查的来源追到实际行为，找出能改变建议的关键证据。技术调研、技能评估和方案访谈可分别使用。

- `$gs-technique-study 对照已安装版本和发行说明，判断批量导出是否保留同名对象。标出哪些结论只有文档依据。`
- `$gs-technique-study 比较这两个 Skill 的独立能力、依赖、授权和重复内容，只给建议，不安装。`
- `$gs-technique-study 这份评测说新版全部通过。核对用例、实际加载的版本和执行记录，判断它能否证明新版有改进。`
- `$gs-technique-study 分轮访谈，帮我确定模型交付格式。先厘清可编辑的含义，最后整理决策和需要重审的条件。`

[技能入口](skills/gs-technique-study/SKILL.md) · [研究与决策](skills/gs-technique-study/references/decisions.md)

## gs-Code to Video

从镜头表生成可复现的动画，按场景需求选用实拍合成、fframes、Remotion 或着色器。包含独立的帧与音频采样换算脚本。各渲染器按项目单独准备。

- `$gs-code-to-video 设计一段六秒的标题动画，第 48 帧进入文字，第 120 帧切到标志。检查逐帧渲染与跳帧时的音画落点。`
- `$gs-code-to-video 按这段配乐调整镜头快慢，让颜色在重音上冲出，随后沿表面晕开。检查动作首帧与覆盖峰值。`
- `$gs-code-to-video 检查这段程序化动画靠近镜头时出现的棱角和闪烁。用相同帧对照几何、材质和编码结果。`

[技能入口](skills/gs-code-to-video/SKILL.md) · [时间线和成片](skills/gs-code-to-video/references/motion.md) · [音乐卡点与运镜](skills/gs-code-to-video/references/beat-sync.md) · [着色器和后期](skills/gs-code-to-video/references/shading.md) · [镜头返修与成片回归](skills/gs-code-to-video/references/regression.md)

## gs-Artifex

gs-Artifex 是库中首个发布的 Skill，面向数字艺术与视觉创作。它涵盖二维设计、三维建模、环境构建、动画、动态影像、程序化生成、着色器与交互体验。

可以从一张插画、一段动作、一种材质或可交互的作品开始，题材、风格和制作顺序由创作者决定。现有技术指南重点覆盖 Blender、Unreal Engine、Three.js 与着色器。仓库附 Windows 版 Blender MCP 安装入口和 Unreal Engine 原生 MCP 按需连接器。

### 调用示例

在支持 Skill 的客户端选择 gs-Artifex，在 Codex 中可用 `$gs-artifex` 调用。

- `$gs-artifex 为这张双色海报调整图形与文字的层次，保留粗糙的套印效果，给出可编辑的 SVG。`
- `$gs-artifex 评审这个素材浏览面板，保留现有筛选方式，让用户更容易比较贴图。区分截图能看出的问题和需要实测的部分。`
- `$gs-artifex 让这组抽象图形按音乐重拍聚散，保留手绘抖动，检查循环衔接。`
- `$gs-artifex 分析这段三维搭建过程片，说明哪些状态需提前保存，哪些分解动画能在完工后补做。只给方案。`
- `$gs-artifex 保持这个空间的洁净和冷白色调，查清为什么金属看起来像塑料。先给诊断，不修改。`
- `$gs-artifex 这是一个没有大气的低重力环境。在 Blender 里按已有模型验证接触、散布和尺度，保留可编辑控制。`
- `$gs-artifex 在 UE 中检查这段移动视角的高光闪烁，区分材质、反射和采样原因。`
- `$gs-artifex 这个模型导出后变灰了。对照 Blender 源对象、当前帧的求值结果和独立导出物，先找出差异发生在哪一步。`
- `$gs-artifex 用 Blender 制作可编辑的模块化展厅，在 UE 中检查移动视角下的反射和接缝。`
- `$gs-artifex 仅用 Three.js 生成可在浏览器中自由探索的空间。提供可重复的随机种子，并检查窄屏画幅与材质细节。`

[Skill 入口](skills/gs-artifex/SKILL.md) · [现场制作](skills/gs-artifex/references/live.md) · [尺度与表面](skills/gs-artifex/references/form.md) · [环境分布与光](skills/gs-artifex/references/fields.md) · [三维分解动画](skills/gs-artifex/references/breakdown.md) · [镜头与交付](skills/gs-artifex/references/view.md)

[界面设计与评审](skills/gs-artifex/references/interface.md) · [Three.js 制作与验收](skills/gs-artifex/references/threejs.md) · [着色器迁移](skills/gs-artifex/references/shaders.md)

## gs-Scroll Story

- `$gs-scroll-story 滚动到第二章再拉宽窗口，画面没变，侧栏却选中第一章。检查阅读位置、当前项和键盘焦点，缩回窄屏再验证。`

[技能入口](skills/gs-scroll-story/SKILL.md) · [视频定位与降级](skills/gs-scroll-story/references/media.md)

## 使用 CC Switch 管理多个客户端

Praxis GS 是公开仓库。已添加 `goushi-1/praxis-gs` 的用户可刷新仓库列表，搜索 `gs-`。

在 CC Switch 的 Skills → 仓库管理中添加 `https://github.com/goushi-1/praxis-gs`，分支选 `main`。从「仓库」选择要安装的 Skill，在「安装到」选择需要的应用。核对「已安装」里的来源为 `goushi-1/praxis-gs`。后续使用「检查更新」并按需更新各项技能，保留既有应用开关。每台电脑分别检查。CC Switch 不会执行仓库根目录的安装脚本。

**从旧名称迁移**

技能目录和调用名都已加上 `gs-`，例如 `artifex` 改为 `gs-artifex`。更早的 `worldcraft` 也迁移到 `gs-artifex`。原有 MCP 可继续使用。

1. 保存旧版的本地修改，记下各技能启用的应用。
2. 刷新仓库，按上表核对新名称。如果「已安装」仍列出旧名，从「仓库」安装对应的 `gs-` 技能，按原设置选择应用。
3. 在新会话确认新调用名可用，再停用同一技能的旧版，避免重复触发。常用提示词里的调用名也要一并更新。

已有 Git 工作区可用 `git remote set-url origin https://github.com/goushi-1/praxis-gs.git` 更新地址，核对本地改动后执行 `git pull --ff-only origin main`。后续使用 `artifex.py`。

来源显示「本地」时，单独添加仓库不会改变已有条目的来源。先备份主副本和各客户端的差异，核对仓库版本，处理同名冲突后再从仓库安装。不要从旧主副本直接重新同步。更新前保留本地编辑，CC Switch 的更新操作可能覆盖它们。

已有仓库检出时可运行以下命令。审计只读，MCP 安装与更新仅适用于 Windows。使用真实安装路径。无需 MCP 时可跳过连接器步骤。

```powershell
# 比较本机源码、常规主目录、Codex 与发现的客户端文件
py -3.13 artifex.py audit
# 用 GitHub main 对应提交的归档逐文件核对，需 Git 和网络
py -3.13 artifex.py audit --online
# 仅配置 Codex 连接器及所选 Blender MCP，不写 Skill
py -3.13 artifex.py mcp-only --blender "C:\Apps\Blender\blender.exe" --ue "C:\Apps\UE_5.8"
# 快进更新本地源码并仅部署连接器，等同于拉取后执行 install --cc-switch
py -3.13 artifex.py update --cc-switch --ue "C:\Apps\UE_5.8"
```

审计按 SHA-256 比较，换行、额外文件和缺件都会报告。自定义位置用 `--cc-root` 指定主副本中对应技能的目录，用可重复的 `--agent-dir` 指定额外或应当存在的客户端技能目录。未发现的可选客户端不会自动判为缺件。文件一致仅证明内容匹配，注册来源、启用状态与实际加载需在 CC Switch 和对应应用中另验。工具不会直接修改 CC Switch 数据库。

检测到默认的 CC Switch 或通用目录下已有同名技能、或 Codex 技能目录被重定向时，独立安装会停止。自定义存储路径请明确使用 `mcp-only` 或 `--cc-switch`。连接器仍会按原有规则维护 Codex 的 MCP 注册和受管清单。要在其他应用中使用 MCP，在 CC Switch 的 MCP 面板按本机路径单独检查、导入并启用，确保每个条目只有一个配置来源。

## 开发与发布

在 `skills/` 下新增目录时，名称以 `gs-` 开头，只用小写英文、数字和连字符。`SKILL.md` 的 `name` 与目录名一致，`description` 用一行说明适用请求。`agents/openai.yaml` 的 `display_name` 同样以 `gs-` 开头，`default_prompt` 使用完整调用名，如 `$gs-artifex`。

当一个方向有可独立使用的技法和真实案例时，再为它新增技能。各技能自带运行所需的参考资料和脚本，避免跨目录依赖。只把可分发内容放入技能目录。共享 MCP 和仓库维护工具放在技能目录外。新增技能时同步上面的目录，运行 `py -3.13 -B -m unittest discover -v`，检查单独安装、链接和既有技能的兼容性。

在独立 Git 工作区编辑 `skills/<名称>/`，不要直接编辑 CC Switch 主目录或客户端副本。检查测试与差异后，按授权发布到 GitHub，再由每台电脑的 CC Switch 拉取。只改仓库根目录的脚本和文档不会让 Skill 显示可更新。跨设备请重新识别宿主路径与权限，勿复制个人配置或登录信息。

## 独立安装（未使用 CC Switch 托管时）

若检测到同一技能的旧目录，独立安装器会保留原文件并停止。请先备份本地修改，将自行安装的旧目录移出技能搜索路径，再用新名称安装。由 CC Switch 管理的副本请在该应用内迁移。

先用 `py -3.13 artifex.py list` 列出当前检出版本的技能。用 `py -3.13 artifex.py skill-only --skill gs-artifex` 单独安装或刷新指定技能，再用 `py -3.13 artifex.py audit --skill gs-artifex` 核对。将 `gs-artifex` 参数替换为列表中的名称即可选择其他技能。省略名称时默认选择 gs-Artifex。以上操作不安装 MCP。使用 CC Switch 的用户直接在客户端选择技能，跳过独立安装。

仅安装 Skill 需要 Python 3.11 或更新版本。完整连接环境面向 Windows、Codex、Git、PowerShell、已安装的 Blender 与 UE 5.8。以下示例在 PowerShell 中执行，按本机实际位置修改软件路径。没有 py 命令时可改用 Python 解释器绝对路径。

```powershell
git clone https://github.com/goushi-1/praxis-gs.git
Set-Location praxis-gs
py -3.13 artifex.py install --blender "C:\Apps\Blender\blender.exe" --ue "C:\Apps\UE_5.8"
```

- Three.js 路线只需安装 Skill。按项目选用浏览器、Three.js 和构建工具，安装器不捆绑这些依赖。已有所需 MCP 的用户也可只更新 Skill。
- 只装技法可用 `py -3.13 artifex.py skill-only`，不会更改 MCP。Skill 位于 CODEX_HOME 下的 skills/gs-artifex，默认使用用户目录下的 .codex。
- 完整安装复用已注册的 Blender MCP。新装指定 Blender 时，脚本从 [newo-ether/blender-mcp](https://github.com/newo-ether/blender-mcp) 克隆指定发布标签并执行其官方安装器，默认固定 v1.16.1。安装范围包括选定的 Blender 扩展、Python 服务和 Codex 注册，跳过 Claude 及上游 Skill。安装前检查上游来源和脚本。未指定 Blender 路径时只报告检测结果。已有服务时按输出检查相应 Blender 版本是否也有已启用的扩展。
- UE 连接器使用 Python 标准库。检查给定引擎目录中的 ModelContextProtocol、EditorToolset 和编辑器程序，注册用户级 unreal-mcp。不会下载引擎、分发 Epic 插件或修改项目描述文件。遇到缺失请在 Epic 官方安装渠道核对引擎组件。
- 保留其他服务配置。配置变更前在本机创建备份，避免公开分享这些文件。遇到自定义同名条目或本地修改时先核对差异。安装后重新加载 MCP 或开启新会话。第三方安装器和宿主插件受各自许可与权限约束。

## 运行与诊断

```powershell
py -3.13 artifex.py check --ue "C:\Apps\UE_5.8"
py -3.13 artifex.py launch --ue "C:\Apps\UE_5.8" --project "D:\Scenes\Scene.uproject"
```

只需运行正在读写的宿主。要编辑已有场景，先在对应软件载入目标文件。Blender 启用对应扩展和连接服务，再调用实例发现工具。UE 可用上面的 launch 为本次启动启用原生服务。已由其他流程开启同一项目时不要重复启动。MCP 能修改工程，只连接可信客户端和目标文件。

UE 连接器通过标准输入输出接入 Codex，按需连接 127.0.0.1 的 8000 端口。只接受本机回环上由 UnrealEditor 或 UnrealEditor-Cmd 监听的服务。编辑器关闭时连接器仍可加载，editor_status 会明确报告离线。UE 启动后再查 editor_status、list_toolsets 和 describe_toolset，确认目标世界后按实时参数调用 call_tool。连接中断时不自动重放写操作。检查进程名不能替代身份认证，仅限受信任的本机使用。

Blender 扩展文件存在不代表已经连接。UE 编辑器就绪不代表游戏世界已经运行。仅需学习技法、离线准备或查询上游版本时可以关闭两边软件。

## 独立安装的更新

```powershell
# 查看本地版本、Blender MCP 最新稳定版与 gs-Artifex 远程提交
py -3.13 artifex.py check --online --ue "C:\Apps\UE_5.8"

# 从官方 main 快进拉取 Praxis GS，更新 gs-Artifex 和 UE 连接器
py -3.13 artifex.py update --ue "C:\Apps\UE_5.8"

# 明确选择同时跟进 Blender MCP 最新稳定版，也可将 latest 换为指定 vX.Y.Z
py -3.13 artifex.py update --blender "C:\Apps\Blender\blender.exe" --blender-tag latest --ue "C:\Apps\UE_5.8"
```

更新命令会运行拉取后的安装代码。仅对可信仓库使用。先保存工作、关闭待升级宿主并阅读发布说明。更新要求干净的 main 分支与官方 HTTPS origin。Blender MCP 同版本时复用，更新前请核对各个 Blender 版本的扩展兼容性。UE 原生插件随 Epic 引擎更新，换版本后重新指定引擎路径并验证工具集。没有常驻更新进程，不会在制作过程中静默替换软件。

## 验证范围与回退

`py -3.13 -B -m unittest -v test_artifex` 使用临时目录和本地协议测试，无需运行两款软件。Windows 下实测过 UE 5.8.4 离屏空场景的离线、连接、列工具集、读取工具说明与退出，以及既有 Blender MCP 1.16.1 的实例发现。未覆盖所有编辑操作、全新机器安装或任意新版本的兼容性。

回退时关停相关客户端，按备份对照恢复对应 MCP 配置段，保留后续个人修改。Skill 与连接器可从原提交重新部署。不要把用户目录的配置、项目、素材或引擎二进制提交到此仓库。
