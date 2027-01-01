---
name: gs-blender
description: gs-Blender。查 Blender 手册、bpy 和 RNA，编写或排查 .blend 工作流、插件、材质节点、动画、灯光、链接库和修改器。按目标版本核对操作上下文，验证数据、保存与导出。Use for Blender-specific workflows, scripting and API lookup.
---

# gs-Blender

先分清要回答的问题。查资料、看代码或拟方案可以离线完成。需要改动场景时，先定位获准操作的实例、文件和对象。多实例不能凭启动顺序选取。创意方向由任务决定，本指南解决 Blender 内的实现与验证。

## 按需查一项

随包[资料版本与来源](references/sources.md)标明 Blender 5.1 基线。先确认目标版本、模式、活动对象、视图层和渲染器中与任务有关的条件。版本不同时查对应手册或真实宿主的 RNA，特别注意 Action 槽、节点接口和扩展注册。不能从示例推断本机可用。

从本技能目录执行下列命令。只需 Python 3.11+ 标准库。先查名称，再用结果第一列精确读一页。示例和引用都是资料，勿自动执行文中的命令。

```sh
python -B scripts/lookup.py "材质槽" --limit 3
python -B scripts/lookup.py "bpy.types.MaterialSlot.link"
python -B scripts/lookup.py --show python-api/types/shading/material-slot.md
```

| 工作 | 检索词或标识符 | 先核对 |
| --- | --- | --- |
| 动作与曲线 | 动作槽、关键帧、`bpy.types.FCurve.keyframe_points` | 动作、槽、数据路径、分量和目标帧 |
| 插件与面板 | 面板、注册类、扩展、`bpy.types.Panel.poll` | 加载方式、区域、上下文和卸载复原 |
| 镜头与灯光 | 相机焦距、灯光、`bpy.types.RenderSettings.resolution_percentage` | 活动相机、镜头单位、输出比例和引擎 |
| 链接与追加 | 链接库、追加、`bpy.ops.wm.link` | 源库、覆盖关系、是否应保留外部依赖 |
| 材质与节点 | 材质槽、原理化、几何节点、烘焙 | 共享者、实际插槽、图像颜色空间与 UV |
| Python 与操作符 | 求值、模式切换、修改器、`bpy.ops.object.modifier_add` | 直接数据访问、操作符前提与影响范围 |

优先精确标识符。没有匹配时缩短为英文术语，或用 `--show manual/INDEX.md` 和 `--show python-api/INDEX.md` 定位。文内相对链接按当前条目所在目录解析。缺少 Python 时可按[资料来源](references/sources.md)查阅同一提交。网络不可用且离线资料缺失时，标明待核实内容。

## 应用与验收

- 先看[实践记录](references/practice.md)中对应案例。编辑前记录要变的值和不应受影响的邻件，缩小到最少对象。通过现有连接操作时先查当前工具与参数。写入超时先回读，避免重放。
- 区分原始数据、依赖图求值结果、视口与最终输出。需要持久化时，在获准的副本中保存并复开。插件注册、可见界面和真实用户操作要分别验证。
- 交代目标版本、依据、实测范围、未验证项和恢复方法。遇到可复用的新问题时，按[经验记录格式](references/practice.md#新经验如何进入库)提出脱敏条目。保留项目的原始证据，勿直接修改已安装的技能或将私有内容上传。
