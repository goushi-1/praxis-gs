# 视频定位与降级

**分别验收顺播和定位。** 用带帧号的片源检查时钟推进与实际尾帧。另测首尾折返、相邻帧和乱序跳转。`seeked` 后在下一次绘制和停稳时分别读回编号，超时、错帧分开计。`canPlayType`、`playing` 或全局 `ready` 都不能证明屏幕上是目标帧。

- **顺播超时。** 先确认响应与片源有效。VP9/WebM 卡住时用 `ffmpeg -n -i in.webm -map 0:v:0 -an -c:v copy -tag:v vp09 -movflags +faststart out.mp4` 只换封装，检查封装对加载的影响。此命令只保留视频。启动超时或解码失败就清理旧元素，对每个备选源最多尝试一次。若浏览器拒绝自动播放，显示播放按钮。
- **频繁跳转。** 同时只做一次定位，等候区只留最新目标。方向按媒体位置变化判断。位图晚到时核对请求版本，滚动已经停止也要重绘。按成功的唯一帧号计覆盖，逐段标记失败。压缩帧和解码位图各设上限，RGBA8 位图约占 `宽 × 高 × 4` 字节。
- **必须精确停帧。** 用 `ffmpeg -n -i in.mp4 -an -vf "scale=640:360:flags=area,tile=3x2" -q:v 2 -start_number 0 s%02d.jpg` 从 16∶9 原片生成图集。按帧号 `i` 取第 `floor(i/6)` 页、第 `i % 6` 格，均从零开始。缺图时保留最后有效画面，关闭依赖新帧的标注。快速反向并故意让旧请求最后完成，确认它不能覆盖新目标。

## 原片能播却停错帧

先核对起始时间偏移，从独立关键帧开始按解码顺序送入，按呈现时间选帧。若要保留视频压缩，可为静音滚动另做定位片，扩大每个画面可被命中的时间区间。以下只适用于零起点、30 fps、90 帧的输入。

```sh
ffmpeg -n -i in.mp4 -map 0:v:0 -an -vf "setpts=4*PTS,fps=30,tpad=start=4:start_mode=clone:stop=8:stop_mode=clone,trim=end_frame=368" -c:v libx264 -threads 4 -pix_fmt yuv420p -preset veryfast -crf 17 -g 30 -sc_threshold 0 -bf 0 -movflags +faststart proxy.mp4
```

核对每个编号连续占四帧，首尾各另留四帧，源有 `F` 帧时总数 `4F+8`。先静音预播到时钟推进且画面可读，暂停并等两次绘制回调后将原帧 `i` 定位到 `(4 + 4*i + 0.5) / 30` 秒。时长和文件大小会增加。不要用作正常顺播或对所有浏览器统一加减帧。

**实测边界。** 2026-12-28，Windows Playwright 1.62.1、WebKit 26.5，本机 HTTP。VP9/WebM 在 HTTP 200、206 及索引前置的对照中，3 秒内均未触发 `loadeddata`。同一视频流封装为 MP4 后能播完，乱序定位仍有错帧。另测含 360 个不同帧号的 H.264 定位片，四帧版在 720p 和 1080p 各命中 460/460，双帧版在 1080p 出现初读正确、随后错帧。结果不代表 Safari 或其他片源。

实现对照见 [Cinematic Scroll 的解码队列](https://github.com/Motionsites-AI/cinematic-scroll/blob/31a0f83770e50f689eb3f6c6cd28430b2f31a47f/plugins/cinematic-scroll-websites/skills/cinematic-scroll-websites/assets/scrub.js#L47-L65)与[位图提交](https://github.com/Motionsites-AI/cinematic-scroll/blob/31a0f83770e50f689eb3f6c6cd28430b2f31a47f/plugins/cinematic-scroll-websites/skills/cinematic-scroll-websites/assets/scrub.js#L67-L96)。
