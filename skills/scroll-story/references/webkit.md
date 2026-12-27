# WebKit 顺播超时与错帧处理

遇到 WebM 等不到首帧、MP4 能播到尾却停错画面时，先分清任务。顺播用可读画面、时钟推进和尾帧验收。需要逐帧同步的标注、拆装和硬切，按目标编号验收。两条路径各自通过后再启用，别按浏览器名称硬编码偏移。

| 需求 | 先试 | 失败时 |
| --- | --- | --- |
| 静音顺播 | 保留已通过的源。VP9/WebM 卡住时试同一条流的 VP9/MP4 | 试已验证的 H.264/MP4，仍失败则显示海报、正文与操作 |
| 精确定位 | 原片乱序跳转不合格时，另制仅供定位的 H.264 代理片 | 首帧、尾帧或反向跳转仍错，切到按编号裁切的图集 |
| 严格对应或禁止预播 | 直接按编号画图集 | 缺图时保留可用画面，关闭依赖该帧的标注，允许重试或跳过 |

## 先隔离容器和播放状态

固定机器与回环 HTTP 服务，核对每种封装对应的 MIME 和 Range 响应。记录 `canPlayType`、实际响应、`loadedmetadata`、`loadeddata`、`playing`、媒体时钟和可读像素。一次只换一个因素。服务器完成 206 响应只证明它发出了数据。

1. 先为静音 VP9 准备一个 MP4 备选。下面的命令只保留首条视频轨。对两个文件分别运行第二条命令，在输出中按顺序比较每个包的大小和最后一列哈希，另查时间基、首个 PTS 和时长。需要音轨、字幕或透明度时独立验收。
2. 在同一位置播放两份文件，验证画面推进并到达尾帧。成功后再单测定位。换封装同时改变了容器、索引和媒体类型，不能据此判定某一个解析器出错。

```sh
ffmpeg -n -i chart.webm -map 0:v:0 -an -c:v copy -tag:v vp09 -movflags +faststart vp9.mp4
ffmpeg -v error -i vp9.mp4 -map 0:v:0 -c copy -f framehash -hash sha256 -
```

[静音换源和图集示例](../scripts/media-fallback.mjs)是独立 ES 模块，适用于同源、无音轨的短片。预先在视频容器外放好海报、正文和按钮。只提供经授权的少量候选源，已知某条失败时下次可以直接选已验证的源。

```js
import { startMutedVideo } from './media-fallback.mjs'

const result = await startMutedVideo(slot, ['vp9.mp4', 'fallback.mp4'], {
  timeoutMs: startupBudgetMs, signal: controller.signal, acceptFrame: checkPixels
})
```

- `slot` 是专用空容器。`playing` 事件只记下初始时钟，等后续 `timeupdate` 显示时间推进、尺寸有效且 `readyState >= 2`。可选同步函数 `checkPixels(video)` 必须返回 `true` 才接受。测试片用已知标记，业务素材按应用定义可用画面。省略探针只验证启动状态。不要把黑场一律判成失败。
- 每个不同 URL 只尝试一次。`timeoutMs` 是每源预算，应按产品等待上限和实测网络分配。失败时清理计时器、监听、旧元素和片源，再创建新元素。`attempts` 保留每次结果。`blocked` 留给用户点击播放，`aborted` 停止，`poster` 保留静态内容。`playing` 返回的 `video` 交给调用方，后续卡顿和结束另管，离开时调用 `result.release()`。切换任务时中止未完成的请求，别让过期结果替换当前画面。

## 用四帧表示一个目标画面

只用于能独立制作定位素材的场景。下例限定源 PTS 从零开始，30 fps 恒定帧率，90 帧。延长每个画面的可命中区间，避开零点和片尾。代价是文件变大、时长变为 368/30 秒，不能用它作正常顺播或音画同步。

```sh
ffmpeg -n -i chart.mp4 -map 0:v:0 -an -vf "setpts=4*PTS,fps=30,tpad=start=4:start_mode=clone:stop=8:stop_mode=clone,trim=end_frame=368" -c:v libx264 -threads 4 -pix_fmt yuv420p -preset veryfast -crf 17 -g 30 -sc_threshold 0 -bf 0 -movflags +faststart proxy.mp4
```

1. 独立解码核对首尾各 4 帧保护区，中间每个编号连续占 4 帧，总数 368，无 B 帧。末尾先多补再裁剪，防止末帧不足。换长度、帧率、时间原点或变帧率源，重新建立编号和时间映射。
2. 静音预播至媒体时钟至少 0.12 秒且出现可读编号，暂停并等两次绘制回调。原始帧 `i` 取代理片 `currentTime = (4 + 4 * i + 0.5) / 30`。进度仍映射到原来的 0 到 89，不能直接乘代理片时长。一次只发一个定位，后续请求只保留最新目标。
3. 在[逐帧检查页](../scripts/seek-check.html)展开准备步骤，通过支持 Range 的本机回环服务选择 `proxy.mp4`。按 `(37 * k) % 90` 遍历全部编号，再检查原来的 12 个跳转点。每次 `seeked` 后第 1 和第 3 次绘制回调都读像素。记录超时与错帧，过期目标不得开放交互。此页也可选择 `vp9.mp4` 检查跳转，顺播仍需单测。

## 让静帧也能精确定位

用未延时的原片生成图集。此例每页 3 列 2 行，15 张 JPEG，每格 640 × 360。单独核对真实帧数与格子顺序。预先准备同尺寸的画布，保持默认坐标变换。

```sh
ffmpeg -n -i chart.mp4 -map 0:v:0 -an -vf "scale=640:360:flags=area,tile=3x2" -frames:v 15 -q:v 2 -start_number 0 s%02d.jpg
```

```js
import { createFrameAtlas } from './media-fallback.mjs'

const atlas = createFrameAtlas(canvas, {
  url: i => 's' + String(i).padStart(2, '0') + '.jpg',
  frames: 90, cols: 3, rows: 2, width: 640, height: 360, timeoutMs: imageBudgetMs
})
const status = await atlas.render(target)
```

只在 `status === 'drawn'` 且目标仍有效时同步标注。`superseded` 和 `disposed` 直接忽略。超时、坏图和尺寸不符保留上次画面，标记当前目标不可用，避免显示错位操作。离开时调用 `atlas.dispose()`。脚本只保留两张已加载图的引用，同时最多加载一页，等待队列只保留最新目标。两张 1920 × 720 图按每像素 4 字节估算约 10.55 MiB，另有在途图、画布和浏览器缓存。

## 桌面实测与反例

2026-12-28，Windows，FFmpeg 7.1，Playwright 1.62.1，浏览器版本和源片见[跨浏览器解码验收](decoding.md)。同源回环 HTTP，1440 × 900、DPR 1。以下只对应这些静音样片和测试构建。

- **封装。** WebKit 26.5 对 720p VP9/WebM 返回 `probably`，服务器发出 206，2.5 秒内仍无 `loadeddata`，VP8/WebM 同样超时。两档 VP9 重封装前后共 180 个视频包的哈希逐一相同。720p 和 1080p 的 VP9/MP4 各三轮都顺播到第 89 帧，随后乱序定位各只中 3/36。其余三个构建各档各一轮命中 12/12。
- **换源。** 仅检查 `playing` 和正的时钟值曾读到不清晰的标记。收紧启动条件后，720p WebM 等待 1.5 秒，分别换 VP9/MP4 或 H.264/MP4，WebKit 各三轮均读到有效编号并顺播到 89。另测 404、迟到响应、所有源失败、取消、探针拒绝或抛错和模拟的 `NotAllowedError`。1.5 秒是本机故障注入参数，不能照搬到真实网络。
- **定位。** 四帧代理在 WebKit 两档各三轮均命中 306/306，Edge、Chromium、Firefox 各档各一轮 102/102。两档代理片大小分别约 2.40 和 4.50 MB。独立用检查页的 640 × 360 测试图复测，四个构建均为 102/102。
- **容易误用的修正。** 无 B 帧片把目标改为 `max(0, (i - 0.5) / 30)`，预播后 WebKit 各档一轮 102/102，Edge 却各只有 3/102。改为 60 fps 每图两帧并加首尾保护，WebKit 各三轮 720p 通过 305/306，1080p 通过 216/306。定位事件超时即失败，即使后来像素正确。
- **图集。** 四个构建分别命中 102/102。连续提交 62 个目标，前 61 个被取代，最终画面为 89。404、损坏、尺寸错误和延迟超时均保留上一帧，恢复后可重试。脚本检查尺寸，无法识别尺寸正确但内容错位的图集，需用标记片复核。

这些对照验证了可用的替代路径，未确定 WebKit 内部根因。未测手机、Safari、带音轨素材或真实网络。参看 [FFmpeg 流复制](https://www.ffmpeg.org/ffmpeg.html#Streamcopy)、[滤镜说明](https://ffmpeg.org/ffmpeg-filters.html)和 [Playwright 浏览器说明](https://playwright.dev/docs/browsers#webkit)。
