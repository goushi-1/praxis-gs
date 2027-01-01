---
name: gs-scroll-story
description: "设计或排查由网页滚动位置驱动的连续叙事，处理可逆进度、跨镜接点、逐帧定位、文案同步与宽窄布局切换后的阅读位置。单次入场动画和离线剪辑无需此流程。"
---

# gs-Scroll Story（滚动叙事）

- **接点**用静帧核对轮廓、方向和文字空间。`N` 段连续变化共享 `N+1` 个边界状态。硬切分别定义两侧，禁止跨镜混帧。
- **进度**按固定区间的实际起止位置 `a < b` 计算。默认显示进度 `s` 等于目标 `clamp((滚动位置−a)/(b−a), 0, 1)`。例如按 `(s,t) = (0,0), (0.25,1), (0.5,1), (1,2)` 分段线性插值，25% 到 50% 之间镜头坐标 `t` 不变，文案仍随 `s` 推进。
- **平滑**只作用于画面、文案和操作共用的 `s`。每帧向目标移动剩余差值的 `1 − 2^(−Δt/h)`，帧间隔 `Δt` 和半衰期 `h > 0` 同单位。目标固定时两次 8 ms 等效于一次 16 ms。跳页或误差足够小时直接对齐。
- **取帧**先把 `t` 限制到 `[0,N]`，段号 `i = min(floor(t), N−1)`。该段含首尾共 `F ≥ 1` 个等间隔帧，取帧号 `k = floor((t−i) × (F−1) + 0.5)`，均从零计。内部接点取下段首帧，终点取末段尾帧。变帧率按对齐起点的呈现时间戳选帧。
- 能按参数绘制就直接求值。视频反复跳转、错帧或启动失败时查[视频定位与降级](references/media.md)。

正滚、回滚、越段直达和恢复历史位置，停稳在同一位置时核对画面、文案及键盘可达性。背景会变化时，在文字停留期间检查最亮、最暗和跨镜时的可读性。`b ≤ a`、用户偏好减弱动态效果或媒体失效时，将正文和操作放回文档流，确认键盘能按阅读顺序到达下一段，失效的固定层不再拦截操作。

布局改变时先明确恢复目标。要回到同一叙事进度，在变化前记下停稳的 `s`，重算范围，待 `a′ < b′` 时用 `a′ + s × (b′ − a′)` 求回目标位置。若约定回到某段正文，按锚点核对可见内容。旧的滚动像素值未必仍对应原来的镜头。用户继续滚动时不要强制跳回。

窄屏目录与宽屏侧栏切换时，用同一章节标识关联正文和导航。从非默认章节拉宽窗口，在侧栏换章再缩回，核对两次切换后的画面、正文和当前项。若只有高亮跳回首章，先查[两套导航是否各自保存选中项](https://github.com/dickwu/apple-design-skill/blob/1a49b2289d23e34be196334786c8d176827586a5/assets/exemplo.html#L657-L665)。若焦点所在控件会消失，检查能否从等效入口继续操作，避免滚动时抢走正文焦点。

接点有叠层交互时，分别在切换前后用点击和键盘走一遍，核对实际命中的控件、可见焦点和结果。退场层即使完全透明也可能挡住下一步。参见[真实界面操作](https://github.com/cursor/plugins/blob/21a2ea88a5d73022a8f8079f6a710399e343113b/cursor-team-kit/skills/control-ui/SKILL.md#L10-L16)与[先测布局再复验](https://github.com/cursor/plugins/blob/21a2ea88a5d73022a8f8079f6a710399e343113b/dyl-stack/skills/dyl-mode/playbooks/bug-fix.md#L7-L10)。

参考 [Cinematic Scroll 的制作规格](https://github.com/Motionsites-AI/cinematic-scroll/blob/31a0f83770e50f689eb3f6c6cd28430b2f31a47f/plugins/cinematic-scroll-websites/skills/cinematic-scroll-websites/references/craft.md#L3-L11)与[按时间平滑的案例](https://github.com/Motionsites-AI/cinematic-scroll/blob/31a0f83770e50f689eb3f6c6cd28430b2f31a47f/plugins/cinematic-scroll-websites/skills/cinematic-scroll-websites/references/prompts/knitwear.md#L59-L74)。
