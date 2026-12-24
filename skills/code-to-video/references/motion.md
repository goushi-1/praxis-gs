# 时间线、字版与视频合成

## fframes 适合怎样的镜头

已有 Rust 工程，或图形、字版、视频叠层反复修改时，可用 fframes 验证。让帧函数按传入的帧绘制，媒体与字体从项目读取，抽取常改的标题、颜色和布局参数。把画面元素命名，便于按时间和位置反馈。复杂物理镜头可先在合适的环境生成，再作为视频层合成。

先核对项目锁定版本和本地帮助。上游当前 Windows 指南涉及共享版 FFmpeg、开发库、LLVM 与 libclang。单独找到 ffmpeg.exe 只能证明有命令行工具。Vulkan、CPU 后端、字体和解码支持需按具体构建确认。不要直接执行网上的一键安装管道。

在已信任、依赖就绪的项目中，以下命令分别检查帮助、静帧、节奏、异常跳变、短样与全片。Intro 是示例场景名，替换为实际名字。命令会构建工程或写出文件，先确认工作目录和输出目标。只读评估时仅检查现有产物和文档。

```sh
cargo run --release -- --help
cargo run --release -- frame 2s
cargo run --release -- strip Intro -n 8
cargo run --release -- inspect --pops
cargo run --release -- render Intro --draft
cargo run --release -- render
```

突然变化可能来自有意的硬切。查切点左右帧，慢动作可用 `onion` 检查轨迹。需要交互审片时才开 `preview --json`。查看 stderr 中的解码错误、着色器失败和后端回退。草稿适合判断节奏，字重、细线与边缘必须回到交付尺寸。

参考 [fframes 项目](https://github.com/dmtrKovalenko/fframes) 和 [上游 fframes-video](https://github.com/dmtrKovalenko/fframes/blob/main/skills/fframes-video/SKILL.md)。

## Remotion 适合怎样的镜头

已有 React 组件、数据驱动排版、多语言字幕或多画幅版本时，优先试同一个 Composition 配不同输入。由合成配置确定帧率和画幅，按内容重新布局。等待字体与媒体就绪，测试最长文本、标点、缺字、换行和安全边界。

在父组件中取全局帧，在 Sequence 内取局部帧。下例把入场过程限制在镜头自身的前 12 帧，传入的全局帧保留给跨切点节拍。

```tsx
import {Sequence, useCurrentFrame} from 'remotion';

function Caption({beatFrame}: {beatFrame: number}) {
  const local = useCurrentFrame();
  const u = Math.min(1, Math.max(0, local / 11));
  const y = 18 * (1 - u) ** 3;
  return <div style={{opacity: u, transform: `translateY(${y}px)`,
    color: beatFrame >= 60 ? '#ffd080' : 'white'}}>第一束光</div>;
}

export function Shot() {
  const frame = useCurrentFrame();
  return <Sequence from={48} durationInFrames={72}>
    <Caption beatFrame={frame} />
  </Sequence>;
}
```

把 Shot 用在顶层合成中。第 48 帧局部时间为 0，第 59 帧入场结束，第 60 帧变色，第 120 帧不再显示。用稳定种子生成布局，避免按系统时间、CSS 实时动画或渲染次序驱动。手动拖动时间线、从中间开始渲、并发渲染都应保持这些边界。

参考 [Remotion 官方技能](https://www.remotion.dev/docs/agents/skills)、[局部帧](https://www.remotion.dev/docs/use-current-frame)、[Sequence](https://www.remotion.dev/docs/sequence) 和 [确定性随机数](https://www.remotion.dev/docs/random)。

## 如何比较两条路线

取相同的短片、复杂文字、透明标志和同步声。控制输入分辨率、帧率、字体、采样、编码质量和硬件。分别计首次准备、只改一句标题后的预览、整片导出和峰值内存。比较跳帧定位、字形边缘、透明边和首尾音画误差。若只在一种环境完成了测试，记录另一种为未测。不要套用上游基准倍数。

## 文件验收

在只读检查本地成片时，按实际工具路径使用以下命令。首条检查流信息并计数，次条解码主画面和可选音轨。高分辨率长片优先抽查，再按任务需要完整解码。

```sh
ffprobe -v error -count_frames -show_entries stream=index,codec_type,codec_name,width,height,avg_frame_rate,nb_read_frames,start_time,duration,sample_rate,channels,color_space,color_transfer,color_primaries -of json film.mp4
ffmpeg -v error -xerror -i film.mp4 -map 0:v:0 -map "0:a?" -f null -
```

平均帧率不能证明帧间隔恒定。若怀疑停顿，读取异常区间的逐帧显示时间戳并对照画面。音频以解码后的实际起音为准，留意编码器前置填充、编辑列表和重采样。对照 [FFmpeg](https://ffmpeg.org/ffmpeg.html) 与 [ffprobe](https://ffmpeg.org/ffprobe.html)。
