---
name: gs-technique-study
description: "拆解公开案例或获准研究的源码，核对一手证据、比较技术方案、评估候选 Skill。也适用于明确要求的方案访谈或决策记录。Use for technical research and design interviews."
---

# gs-Technique Study（技术拆解）

只需查证一个事实时，直接给出结论、适用版本和对应出处。比较方案、核对规范适用范围或分轮挑战设计时，按需查[研究与决策](references/decisions.md)。查找、整理或审查技能时，另看[候选包与评测](references/decisions.md#查找或整理-skill)。只有明确要求访谈时才进入问答流程。单纯的风格点评、代码改写或执行已有计划无需展开调研。

## 从现象追到机制

1. 界定要解释的行为。有多种解释时选能区分它们的最小输入。可复位时锁定基准，只改一项再恢复，分记操作、过渡和稳态。不可复位就对比事件顺序。只有录像时记时间码，内部机制留作假设。
2. 有源码时固定版本，从目标入口追到状态写入、读取和可见输出，核对触发条件与失败分支。研究演示就从演示入口追，推及线上前先确认部署版本与实际调用。索引和测试夹具只作线索。见 BlueprintBin 的[目录入口](https://github.com/portons/blueprintbin/blob/5c4b10e5a0e16e523679d917c3192bfe31e19263/lib/catalog.mjs#L43-L71)与[证据校验](https://github.com/portons/blueprintbin/blob/5c4b10e5a0e16e523679d917c3192bfe31e19263/pipeline/verify.mjs#L103-L138)。
3. 区分实测、源码、作者说明与推断。实测记环境和操作，源码记提交、路径和行段。反例出现就缩小结论，注明待证项。[复核新版本](https://github.com/portons/blueprintbin/blob/5c4b10e5a0e16e523679d917c3192bfe31e19263/docs/pipeline.md#L75-L84)时，仅行号变化就更新定位，逻辑或默认值变化就重测，找不到对应实现时限定在旧版。
4. 去掉项目名，写清适用条件、步骤、代价和失败判据。换个任务复验，未验证的迁移标为推断。仅做研究时对原项目只读，代码与素材分别核实授权。

用词会改变研究方向时，先把原话拆成可区分的现象。例如“拖动时卡”可能是输入事件晚到，也可能是画面迟迟没更新。对齐输入、处理和呈现时刻，先找延迟出现在哪一段。只有录屏时，保留无法区分的解释。借用相邻领域的术语时，核实原出处，说明类比在哪个条件下失效。

把现在怎样运行和当初为何这样设计分开。前者看实际调用与输出，后者查引入这项选择的提交、讨论或决策记录。缺少记录就保留为推断。若只能增加一次试验，优先选结果会改变建议的那次。

参见[问题辨析](https://github.com/cursor/plugins/blob/21a2ea88a5d73022a8f8079f6a710399e343113b/pstack/skills/reframe/SKILL.md#L7-L16)、[在原范围内深化验证](https://github.com/cursor/plugins/blob/21a2ea88a5d73022a8f8079f6a710399e343113b/pstack/skills/sharpen/SKILL.md#L7-L16)与[追溯设计原因](https://github.com/cursor/plugins/blob/21a2ea88a5d73022a8f8079f6a710399e343113b/pstack/skills/why/SKILL.md#L7-L9)。
