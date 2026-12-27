# 媒体选型、定位和失败处理

## 按访问方式选实现

先让标题、必要信息、第一张可见画面和最终操作脱离解码链。用同一段样本测首次可见、首次可操控、跨段急停、反向定位和峰值内存。只有当前方案达不到目标时才增加复杂度。

| 条件 | 首选试验 | 失败信号与下一步 |
| --- | --- | --- |
| 变化能由少量参数表示 | 从绝对进度求几何、遮罩或关键姿态 | 依赖累计步数会让跳页结果漂移。改为直接求值，或从就近检查点恢复 |
| 片段易定位、可接受少许时间误差 | 设置 `currentTime` 定位，跳转中只保留最新目标，完成后再比对 | 快速反向总看到旧帧时，核对实际呈现时间、关键帧间距和定位开销 |
| 短片往返频繁、可预读 | 播放时用 `requestVideoFrameCallback` 按呈现时间登记已取得的帧 | 回调可能漏帧。统计覆盖和最大缺口，补采、用邻帧或退到接点图 |
| 长片或需要可控逐帧访问 | 按段拆封装，在支持的设备上用 Worker 和 `VideoDecoder` 解码当前段与近邻 | 先验证编码配置、跨域可读、依赖可用和内存。任一不满足就退到更简单路径 |

视频跳转或分段解码时，检查关键帧之间的依赖。从能独立解码的位置开始，按解码顺序送入，按呈现时间选择显示帧。恒定间隔、包含两端的段可按帧数定位。`N` 段的 `t` 先限制在 [0,N]，段号 `i = min(floor(t), N−1)`，片内比例 `u = t−i`。段有 `F` 帧时取最近的 `u × (F−1)`，恰好半帧时取较大序号。整数接点取下一段首帧，终点取最后一段尾帧。单帧段始终取第 0 帧。可变帧率按目标时间与呈现时间戳选帧，先统一时基和起始偏移。

## 控制异步与内存

1. 分别记录各段未请求、准备中、可画、失败。队列结束仍可能缺一整段。目标变了就合并过期请求。旧帧可按预算缓存，但提交到画布前重新检查当前目标，避免反向滚动时被晚到结果覆盖。
2. 先画目标帧，缺失时按允许的误差取同镜近邻，再退到已就绪的接点图或静态说明。不能跨硬切混帧。邻帧也没有时保留有意义的首屏，避免空画布遮住正文。
3. 给解码中数据、压缩帧、位图、画布和 GPU 副本分别估算上限。40 张 RGBA8 位图仅像素就要 `40 × 宽 × 高 × 4 / 2²⁰` MiB，1080p 约 316.4，720p 约 140.6。限制位图张数无法限制全片压缩帧。优先降分辨率、缩短预读范围，淘汰时释放不再引用的位图和解码帧。
4. 需要铺满时按源宽高和容器宽高求较大缩放比。将源图焦点映射到目标位置，把偏移夹在不露底的范围内。逐接点检查窄屏主体、字幕和按钮。无法兼顾时另做裁切或让文字回到文档流。

## 回滚卡顿、叠影和假进度

- **按运动方向预取。** 从片段坐标的变化判断方向。若分镜内有倒放，滚轮方向与取帧方向可能相反。目标帧优先，留少量反向余量。用片段号与片内归一化位置衡量缓存距离，避免把相邻两段的末帧和首帧当成远邻。急停反向后检查是否仍只解旧方向。
- **先确定能否混帧。** 对连续帧序号 `x`，低位取向下取整，高位取向上取整，后一帧权重为小数部分。只在同镜、两张目标帧都就绪且内容适合时混合。缺一帧时先退到单帧，不把远处替补当作相邻帧。快速横移、细字和高反差边缘先查双轮廓。静止后目标帧晚到也要触发重绘。
- **按实际就绪项计数。** 并行转换可能乱序结束。假设预期 10 帧而仅第 9 帧先到，按帧号写入的 JavaScript 数组长度已是 10，实际只准备了 1 帧。用已成功的唯一索引数跟踪覆盖，另记可连续播放的范围和当前目标可否绘制。失败与成功都要清除在途标记，重试次数设上限。
- **把传输和呈现分开测。** 在支持渐进读取的路径上，可试用[把 MP4 索引移到文件前部的编码配置](https://github.com/Motionsites-AI/cinematic-scroll/blob/31a0f83770e50f689eb3f6c6cd28430b2f31a47f/plugins/cinematic-scroll-websites/skills/cinematic-scroll-websites/references/media.md#L26-L33)。若实现先取完整片段再拆封装，仍要等全段到齐。测首屏时记录海报可见、片段下载完成、首个目标帧可画三个时刻。移动端低分辨率副本也要重新检查每个接点的裁切和文字对比。

[制作规格](https://github.com/Motionsites-AI/cinematic-scroll/blob/31a0f83770e50f689eb3f6c6cd28430b2f31a47f/plugins/cinematic-scroll-websites/skills/cinematic-scroll-websites/references/craft.md#L3-L11)说明了统一时间驱动与文案窗口。[解码任务](https://github.com/Motionsites-AI/cinematic-scroll/blob/31a0f83770e50f689eb3f6c6cd28430b2f31a47f/plugins/cinematic-scroll-websites/skills/cinematic-scroll-websites/assets/scrub.js#L16-L45)、[准备状态](https://github.com/Motionsites-AI/cinematic-scroll/blob/31a0f83770e50f689eb3f6c6cd28430b2f31a47f/plugins/cinematic-scroll-websites/skills/cinematic-scroll-websites/assets/scrub.js#L47-L65)和[方向预取与画帧](https://github.com/Motionsites-AI/cinematic-scroll/blob/31a0f83770e50f689eb3f6c6cd28430b2f31a47f/plugins/cinematic-scroll-websites/skills/cinematic-scroll-websites/assets/scrub.js#L76-L88)可对照实际取帧过程。示例模块会在相邻帧就绪时[尝试混合](https://github.com/Motionsites-AI/cinematic-scroll/blob/31a0f83770e50f689eb3f6c6cd28430b2f31a47f/plugins/cinematic-scroll-websites/skills/cinematic-scroll-websites/assets/scrub.js#L89-L96)，计算器默认只报最近帧。乱序到达和替补叠影是据此设计的故障测试，未断言原站已发生。

完整的跨浏览器测试步骤、测量口径与结果示例见[解码验收](decoding.md)。对缺帧、晚到帧和静帧回退分别计数。

## 有意制造失败

- 让中间段失败、其余段正常。滚过该段再回退，确认失败可见、正文可达，后续段能恢复。让旧段最后完成，确认不会覆盖新位置。
- 快速跨到终点后立刻退回。检查是否越界、自动收尾是否继续向前、已淡出的入口是否还接收焦点。以键盘、触屏和浏览器后退分别复查，按实测记录。
- 测试减少动态效果、禁用解码和极窄视口。若只停在首图并把后文锁在不可见层，仍算失败。

## 可核对的设计来源

对 [Cinematic Scroll 的固定版本](https://github.com/Motionsites-AI/cinematic-scroll/blob/31a0f83770e50f689eb3f6c6cd28430b2f31a47f/plugins/cinematic-scroll-websites/.claude-plugin/plugin.json#L1-L9)先做静态研究，随后单独运行取帧模块。[媒体计划](https://github.com/Motionsites-AI/cinematic-scroll/blob/31a0f83770e50f689eb3f6c6cd28430b2f31a47f/plugins/cinematic-scroll-websites/skills/cinematic-scroll-websites/references/media.md#L5-L18)和[叙事说明](https://github.com/Motionsites-AI/cinematic-scroll/blob/31a0f83770e50f689eb3f6c6cd28430b2f31a47f/plugins/cinematic-scroll-websites/skills/cinematic-scroll-websites/references/craft.md#L3-L11)可查接点与进度的组织。[分段解码](https://github.com/Motionsites-AI/cinematic-scroll/blob/31a0f83770e50f689eb3f6c6cd28430b2f31a47f/plugins/cinematic-scroll-websites/skills/cinematic-scroll-websites/assets/scrub.js#L16-L45)在 Worker 内用 MP4Box 拆出视频样本，解码后通过 OffscreenCanvas 生成 JPEG 帧，[准备流程](https://github.com/Motionsites-AI/cinematic-scroll/blob/31a0f83770e50f689eb3f6c6cd28430b2f31a47f/plugins/cinematic-scroll-websites/skills/cinematic-scroll-websites/assets/scrub.js#L47-L65)与[位图缓存](https://github.com/Motionsites-AI/cinematic-scroll/blob/31a0f83770e50f689eb3f6c6cd28430b2f31a47f/plugins/cinematic-scroll-websites/skills/cinematic-scroll-websites/assets/scrub.js#L67-L74)各管不同状态，[取帧兜底](https://github.com/Motionsites-AI/cinematic-scroll/blob/31a0f83770e50f689eb3f6c6cd28430b2f31a47f/plugins/cinematic-scroll-websites/skills/cinematic-scroll-websites/assets/scrub.js#L89-L96)仍依赖可用素材。

[回调采集](https://github.com/Motionsites-AI/cinematic-scroll/blob/31a0f83770e50f689eb3f6c6cd28430b2f31a47f/plugins/cinematic-scroll-websites/skills/cinematic-scroll-websites/references/prompts/knitwear.md#L59-L74)、[跳转节流](https://github.com/Motionsites-AI/cinematic-scroll/blob/31a0f83770e50f689eb3f6c6cd28430b2f31a47f/plugins/cinematic-scroll-websites/skills/cinematic-scroll-websites/references/prompts/freight-services-hero.md#L68-L74)和[自动收尾](https://github.com/Motionsites-AI/cinematic-scroll/blob/31a0f83770e50f689eb3f6c6cd28430b2f31a47f/plugins/cinematic-scroll-websites/skills/cinematic-scroll-websites/references/prompts/coffee-spiral-scroll.md#L308-L319)是不同场景的制作规格。本次未安装完整插件，也未运行这些示例站点。测试集中在取帧模块与浏览器原生定位。仓库有[代码许可](https://github.com/Motionsites-AI/cinematic-scroll/blob/31a0f83770e50f689eb3f6c6cd28430b2f31a47f/LICENSE#L1-L9)，使用媒体需另核其来源。
