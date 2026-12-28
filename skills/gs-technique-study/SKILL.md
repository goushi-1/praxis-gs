---
name: gs-technique-study
description: "从公开案例或获准研究的源码提炼可复用机制，核对证据、竞争解释和失败条件。适合研究与方案比较，不用于单纯的风格点评或代码重构。"
---

# gs-Technique Study（技术拆解）

1. 界定要解释的行为。有多种解释时选能区分它们的最小输入。可复位时锁定基准，只改一项再恢复，分记操作、过渡和稳态。不可复位就对比事件顺序。只有录像时记时间码，内部机制留作假设。
2. 有源码时固定版本，从目标入口追到状态写入、读取和可见输出，核对触发条件与失败分支。研究演示就从演示入口追，推及线上前先确认部署版本与实际调用。索引和测试夹具只作线索。见 BlueprintBin 的[目录入口](https://github.com/portons/blueprintbin/blob/5c4b10e5a0e16e523679d917c3192bfe31e19263/lib/catalog.mjs#L43-L71)与[证据校验](https://github.com/portons/blueprintbin/blob/5c4b10e5a0e16e523679d917c3192bfe31e19263/pipeline/verify.mjs#L103-L138)。
3. 区分实测、源码、作者说明与推断。实测记环境和操作，源码记提交、路径和行段。反例出现就缩小结论，注明待证项。[复核新版本](https://github.com/portons/blueprintbin/blob/5c4b10e5a0e16e523679d917c3192bfe31e19263/docs/pipeline.md#L75-L84)时，仅行号变化就更新定位，逻辑或默认值变化就重测，找不到对应实现时限定在旧版。
4. 去掉项目名，写清适用条件、步骤、代价和失败判据。换个任务复验，未验证的迁移标为推断。仅做研究时对原项目只读，代码与素材分别核实授权。
