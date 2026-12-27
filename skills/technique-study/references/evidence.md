# 证据与复核

## 让一条主张能被推翻

按“目标 → 可替换的技术 → 具体实现”组织研究。先用动作和现象查目标，再补工程术语、运行平台、数据单位或 API 缩小候选。检索命中、星数和评审分只决定先读什么。

| 依据 | 最少记录 | 推断边界 |
| --- | --- | --- |
| 界面实测 | 入口、日期或构建、环境、焦点、初态 → 动作 → 中间态 → 稳态、恢复结果 | 控件有值不代表正在生效。看见导出入口不能断言文件或耗时 |
| 源码定位 | 仓库、完整提交、相对路径、行段、符号或分支条件、上游调用与下游用途 | 能证明存在实现。要证明在线版本走了此分支，还要核对部署版本和运行条件 |
| 作者说明 | 文档版本或界面位置、承诺对象与前提 | 硬件分档、默认值和示例值分别核对 |
| 独立推断 | 观察、其他解释、能区分两者的输入、预计结果 | 未运行写“待验证”。算例通过只支持相应关系 |

对交互做 A → B → A′ 时记录初始依赖、允许变化的量和要保持的量。动画、随机种子或异步请求无法复位时，比较事件、数量区间或顺序，不宣称像素一致。没有安全可逆操作时只做静态分析。录像用时间码定位并检查前后相邻画面。

为每个会改变决策的结论留一条短记录。多人复核或跨版本比较时沿用同一问题编号。

- **要判断的事**　预期行为、竞争解释和会影响的选型。
- **可重复的操作**　输入单位、基准条件、唯一变化量、测量时点、恢复动作。
- **实际结果**　命中的分支或可见差异、证据类型和定位。失败也保留。
- **能迁移的部分**　必要前提、失效反例、代价、未测平台及下次重查条件。

## 当证据相互冲突

1. **先校准范围。** 对目录计数，先从产品入口追到实际加载的清单，按标识去重。将可发布内容、草稿、测试夹具分列。例见 [BlueprintBin 的目录入口](https://github.com/portons/blueprintbin/blob/5c4b10e5a0e16e523679d917c3192bfe31e19263/lib/catalog.mjs#L43-L71)。实查该提交的目录树，`content/techniques/` 下有 264 份 `technique.json` 和 482 份 `implementations/*.json`，`tests/fixtures/` 下另有 7 份和 17 份。按同名文件全盘统计会把两类混在一起。
2. **拆开判定每个动词。** “已经提交”“已经绘制”“已经看见”是三件事。输入框变了而滑块未变，先检查回车或失焦提交。界面树能读到提示但透明度为零，分别记录可访问文本和视觉状态。加载队列结束时仍要查失败清单。
3. **逐条判为支持、证据不足或被反例否定。** 范围必须包含所称符号和相关条件。尽量分别定位输入与消费位置，换行号重复引用同一个判断不算交叉验证。找不到有效位置就降为证据不足。出现反例先缩小断言或更正，不能用其他条目的高分抵消。
4. **隔离检查。** 暂时隐藏原结论，只按定位和初态预测结果，再与实际对照。故意换成相邻但不含所称符号的行段，或换到另一设备分支，检查复核能否发现错引。对公开输出另查连续照搬和私有内容。

**例**　“所有设备用同一资源格式”与“本机用了某种格式”要分开验证。发现一个可达的格式选择分支足以质疑前者，但不能证明本机选了哪条。再查本机实际加载项，缺少运行证据就保留未知。

**依据与边界**　BlueprintBin 在该版要求至少两个不同的[有效行段](https://github.com/portons/blueprintbin/blob/5c4b10e5a0e16e523679d917c3192bfe31e19263/lib/guide.mjs#L87-L113)，会把[无法定位的支持项](https://github.com/portons/blueprintbin/blob/5c4b10e5a0e16e523679d917c3192bfe31e19263/pipeline/verify.mjs#L103-L138)降级，并在[审查流程](https://github.com/portons/blueprintbin/blob/5c4b10e5a0e16e523679d917c3192bfe31e19263/pipeline/verify.mjs#L144-L198)中分别处理文字重合、可判定主张数量和矛盾项。具体数量属于该项目的发布规则，简单问题按需要取证。

## 一次完整复核

**问题**　岸边物体被拉进水里时，为什么只还原颜色仍可能看到异常色带？

1. 从 [BlueprintBin 的水面索引](https://blueprintbin.com/water-surface-effects)找到[一条实现及其引用](https://blueprintbin.com/water-surface-effects--wave-harmonic-crest)。把它作为线索，按[条目记录的提交和路径](https://github.com/portons/blueprintbin/blob/5c4b10e5a0e16e523679d917c3192bfe31e19263/content/techniques/water-surface-effects/implementations/wave-harmonic-crest.json#L25-L45)回到上游。
2. **源码**　Crest 先[计算偏移采样](https://github.com/wave-harmonic/crest/blob/03cad6837584918bfcc9c8cb54b8888b987178cc/crest/Assets/Crest/Crest/Shaders/OceanEmission.hlsl#L191-L211)，再[判前景并选择有效坐标和深度差](https://github.com/wave-harmonic/crest/blob/03cad6837584918bfcc9c8cb54b8888b987178cc/crest/Assets/Crest/Crest/Shaders/OceanEmission.hlsl#L212-L251)。另一个实现 [Wobble FX](https://github.com/dxu/wobble-fx/blob/f9404df33969db2523357747f20a4aa9a2c0207e/realistic-water/docs/pond.mjs#L330-L336)用重建位置相对水面的关系和画面边界来限制偏移。两者的共同要求是拒绝无效命中。前者的深度比较和后者的空间判断各有前提，不能互换阈值。
3. **推演**　取向前为正的线性眼空间深度，水面 6，原背景 8，偏移命中 5。原位置的深度差是 2。若仅还原颜色却沿用 5，深度差 5 − 6 截为非负后会得到 0，后续按深度变化的衰减会错。这里的深度差仅用于检查数据来源，不等于斜向光线路程。
4. **待验证**　把细杆半浸入水中，移动到视口边界。水上段应稳定，水下段仍有折射。分别观察有效坐标、深度差和颜色。故意让深度差仍取无效位置，确认检查能识别错误。若只看最终颜色，浅色背景可能掩盖问题。

这个案例只做固定版本的源码交叉检查和算例推演，未运行引擎。可迁移的步骤是找出同一采样产生的关联量，让它们一起接受或拒绝，再给错误组合设置可辨别的输入。

## 更新和授权

复核时先确认提交、路径和行号可读，再检查符号、上下文、调用条件及可用时的文件对象标识。只移动了行号且语义相同才重定位。逻辑、输入空间或默认值改变就重测。文件消失时保留历史版本，标记当前版本未知。自动校验能查断链和范围，机制是否成立仍需阅读与对照。

方法来源包括 BlueprintBin 的[生产流程](https://github.com/portons/blueprintbin/blob/5c4b10e5a0e16e523679d917c3192bfe31e19263/docs/pipeline.md#L11-L21)、[条目约束](https://github.com/portons/blueprintbin/blob/5c4b10e5a0e16e523679d917c3192bfe31e19263/lib/guide.mjs#L12-L33)、[证据定位](https://github.com/portons/blueprintbin/blob/5c4b10e5a0e16e523679d917c3192bfe31e19263/lib/guide.mjs#L78-L117)与[更新规则](https://github.com/portons/blueprintbin/blob/5c4b10e5a0e16e523679d917c3192bfe31e19263/docs/pipeline.md#L75-L84)。该版本分别列出[仓库代码的 MIT 许可](https://github.com/portons/blueprintbin/blob/5c4b10e5a0e16e523679d917c3192bfe31e19263/LICENSE#L1-L9)和[自有内容的 CC BY 4.0 许可](https://github.com/portons/blueprintbin/blob/5c4b10e5a0e16e523679d917c3192bfe31e19263/CONTENT-LICENSE.md#L1-L5)。引用第三方仓库、模型、字体或素材时分别查其来源和授权。本例保留来源链接与独立分析，不分发原文件。
