---
name: scroll-story
description: "设计或排查由网页滚动位置驱动的连续叙事，处理可逆进度、跨镜接点、逐帧定位与文案同步。单次入场动画和离线剪辑无需此流程。"
---

# 滚动叙事

- **先定边界。** N 段连续变化共享 N+1 个边界状态。先用静帧检查接缝两侧的轮廓、方向和文字空间。硬切分别定义两侧，禁止跨镜混帧。
- **用位置求状态。** 把固定区间内的实际滚动距离 `s` 分段映射到镜头坐标 `t`。例如 `(s,t) = (0,0), (1,1), (2,1), (4,2)`，在 `s=1` 到 `2` 停镜，文案仍按 `s` 进入、停留和离开。画面、文字和可操作状态共用同一显示进度，跳页或回滚无需重放事件。
- **只平滑共享进度。** 半衰期 `h > 0` 与帧间隔 `Δt` 同单位，每帧向目标移动剩余差值的 `1 − 2^(−Δt/h)`。目标不变时，两次 8 ms 应等效于一次 16 ms。跳页或误差足够小时直接对齐。
- **明确端点归属。** 将 `t` 限制到 `[0,N]`，段号 `i = min(floor(t), N−1)`。第 `i` 段有 `F` 个等间隔帧，取 `round((t−i) × (F−1))`，半帧向上取整。内部接点取下一段首帧，终点取最后一段尾帧。变帧率先统一时间原点，再按呈现时间戳选帧。
- **按访问方式选媒体。** 能直接求值的状态优先按参数绘制。媒体反复定位、异步错帧或启动失败时，查[视频定位与降级](references/media.md)。

正滚、回滚、越段直达和恢复历史位置，在同一位置应得到同样的画面、文字和键盘可达性。窗口变化后重算固定范围。范围不足、减弱动态效果或媒体失效时，让正文和操作回到文档流。

参考 [Cinematic Scroll 的制作规格](https://github.com/Motionsites-AI/cinematic-scroll/blob/31a0f83770e50f689eb3f6c6cd28430b2f31a47f/plugins/cinematic-scroll-websites/skills/cinematic-scroll-websites/references/craft.md#L3-L11)与[按时间平滑的案例](https://github.com/Motionsites-AI/cinematic-scroll/blob/31a0f83770e50f689eb3f6c6cd28430b2f31a47f/plugins/cinematic-scroll-websites/skills/cinematic-scroll-websites/references/prompts/knitwear.md#L59-L74)。
