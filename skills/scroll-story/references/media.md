# 视频定位与降级

用编号片**分开验收顺播和定位**。顺播核对时钟推进与尾帧，定位测首尾折返、相邻帧和乱序跳转。`seeked` 后在下一次绘制与停稳时分别读回编号，分计超时和错帧。Canvas 读像素需同源或跨域授权。`canPlayType` 和 `playing` 都不能证明命中。

- **顺播超时**先查响应和片源。VP9/WebM 卡住时用 `ffmpeg -n -i in.webm -map 0:v:0 -an -c:v copy -tag:v vp09 -movflags +faststart out.mp4` 只换封装做对照，输出仅含视频。启动重试设上限，超时或解码失败先清理旧元素再换源。自动播放被拒则显示播放按钮。
- **频繁跳转**时串行定位，等待区只留最新目标，按媒体位置变化方向预取。异步返回先核对请求序号，命中后即使滚动已停也要重绘。按段记录失败，压缩帧与位图分别限额。RGBA8 每张约 `宽 × 高 × 4` 字节。
- **关键帧稀疏的短片**可顺播采集。用 `requestVideoFrameCallback` 的 `mediaTime` 对齐帧号，按成功帧号集合查缺口。回调次数和稀疏数组长度都不能代表覆盖率。整段 `arrayBuffer()` 读完才解码时，`faststart` 无法提前启动解码。
- **精确停帧**可用图集。在新目录放入 16∶9 原片后运行 `ffmpeg -n -i in.mp4 -an -vf "scale=640:360:flags=area,tile=3x2" -q:v 2 -start_number 0 -fps_mode passthrough s%02d.jpg`。`passthrough` 防止变帧率时整页重复。实际解码 `F` 帧应有 `ceil(F/6)` 页。按呈现顺序逐格核对，帧 `k` 对应第 `floor(k/6)` 页、第 `k % 6` 格，均从零计，末页空格不计。缺图时保留上次有效画面，隐藏依赖新帧的标注。快速反向时让旧请求最后完成，确认旧图不覆盖新图。

## 原片能播却停错帧

先核对时间原点。自行解码时从独立关键帧按解码顺序送入，按呈现时间选帧。静音滚动仍需视频压缩时，可扩展每帧的命中区间。以下用 FFmpeg 7.1，输入从零开始、恒定 30 fps、宽高均为偶数。

```sh
ffmpeg -n -i in.mp4 -map 0:v:0 -an -vf "fps=120,tpad=start=4:start_mode=clone:stop=4:stop_mode=clone,setpts=4*PTS" -r 30 -c:v libx264 -threads 4 -pix_fmt yuv420p -preset veryfast -crf 17 -g 30 -sc_threshold 0 -bf 0 -movflags +faststart proxy.mp4
```

原片实际解码 `F` 帧，核对每个编号连续四帧、首尾各另留四帧，共 `4F+8` 帧。实测时将定位片静音预播至少 0.12 秒，确认画面可读，暂停并等两次 `requestAnimationFrame`，再将原片零基帧 `k` 定位到 `(4 + 4*k + 0.5) / 30` 秒。时长和体积增加，仅用于定位，换片源或浏览器需复测。

**实测边界。** 2026-12-28，Windows Playwright 1.62.1、WebKit 26.5，本机 HTTP。VP9/WebM 在 HTTP 200、206 及索引前置的对照中，3 秒内均未触发 `loadeddata`。同一视频流封装为 MP4 后能播完，乱序定位仍有错帧。另测含 360 个不同帧号的 H.264 定位片，四帧版在 720p 和 1080p 各命中 460/460，双帧版在 1080p 出现初读正确、随后错帧。结果不代表 Safari 或其他片源。

实现对照见 [Cinematic Scroll 的整段读取与解码](https://github.com/Motionsites-AI/cinematic-scroll/blob/31a0f83770e50f689eb3f6c6cd28430b2f31a47f/plugins/cinematic-scroll-websites/skills/cinematic-scroll-websites/assets/scrub.js#L16-L45)、[队列](https://github.com/Motionsites-AI/cinematic-scroll/blob/31a0f83770e50f689eb3f6c6cd28430b2f31a47f/plugins/cinematic-scroll-websites/skills/cinematic-scroll-websites/assets/scrub.js#L47-L65)和[位图提交](https://github.com/Motionsites-AI/cinematic-scroll/blob/31a0f83770e50f689eb3f6c6cd28430b2f31a47f/plugins/cinematic-scroll-websites/skills/cinematic-scroll-websites/assets/scrub.js#L67-L96)。
