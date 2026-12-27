# 水体表现

从镜头要看见的现象选做法。平面图形可只表现轮廓和明暗节奏。静水近景先看水底、岸边和环境倒影，交互水面再处理波动与接触。水色、清澈程度和运动速度由场景决定。

## 从水下到水面

| 观察到的问题 | 处理方法 | 反例检查 |
| --- | --- | --- |
| 深浅水同色 | 由水面点和水下命中点估计介质内路程 d。均匀介质逐通道透过率 T = exp(−σ d)，消光系数与距离单位互逆。在线性空间用 T 衰减水底辐亮度，可用介质颜色乘 (1 − T) 近似散射补光。 | 使用同色阶梯，正视与斜视比较。d 趋近零时透射项应接近水底原色。 |
| 斜看仍只见水底 | 用视线与扰动法线的夹角协调反射和透射。介质外向内观察时，正视反射率可用两侧折射率之差与之和的比值平方估计。艺术控制与物理参数分开。 | 同一位置从俯视降到贴水视角。若倒影像贴纸，单独查看反射坐标和混合权重。 |
| 倒影截断或反射出水底 | 平静水域可用镜像相机，沿平均水面裁剪水下物体，排除水面自身。波面扰动采样偏移，越界时逐渐转向有效的环境反射。 | 比较画面边缘、陡波和岸边。全景反射缺少近物视差，必要时换能覆盖该物体的反射方法。 |
| 岸边把前景拉进水下 | 屏幕空间折射偏移后重新读取深度、重建位置，判定命中点位于水体内部且在入水点之后。越界、命中前景或没有有效深度时减弱偏移并选用有效回退。 | 让细杆穿过水面并横移镜头，检查水上段、岸线和屏幕边界。无底水域单独处理，不能把远裁面当作河床。 |
| 焦散随镜头滑动 | 近似光纹锚定受光面或光源投影，用水域范围、光源遮挡和深度调制。若要求图案跟随每道波峰，改由同一波面计算折射光的聚集。 | 停住波面移动镜头，再遮住主光。独立变化的程序纹理只代表视觉近似。 |

## 波峰、接触与飞溅

- 高度场适合每个水平位置只有一个水面高度的区段。几何负责波峰剪影，随高度计算的坡度负责光照，细波只补可分辨的高频。调整网格间距时同时更新导数分母和求解步长。岸边按设定选择反弹、耗散或外流。
- 漂浮体可从多个接触点采样高度差得到倾斜趋势，再根据相对速度和浸入变化回传扰动。近景弯月面限制在接触线附近，离水后撤去。水面翻卷或断裂时可补局部薄膜和水滴，见[交互模拟与反馈](simulation.md)。
- 将泡沫的生成、输运、消散分开。用破浪、碰撞或卷气历史限定生成范围，再在该范围内用噪声分割形状。检查静止物体是否无故持续出泡，水滴回落后是否在正确位置引起响应。

## 水滴折射自己或焦散与波峰脱节

- 把每次绘制要读、要写的图列出来。原机位先绘制不含水面的场景，镜像机位用水面裁剪。水面合成后，空中水滴从还没有画入自身的背景取样，写入另一目标。无飞沫时可跳过复制和叠加。用一颗水滴横穿岸线，检查是否出现自我折射、上一帧残影或错误遮挡。可查[镜像裁剪](https://github.com/dxu/wobble-fx/blob/f9404df33969db2523357747f20a4aa9a2c0207e/realistic-water/docs/pond.mjs#L78-L92)和[飞沫条件分支](https://github.com/dxu/wobble-fx/blob/f9404df33969db2523357747f20a4aa9a2c0207e/realistic-water/docs/pond.mjs#L149-L169)。
- 要表现冲击引起的聚光，可把静水底纹与扰动增益分开。静水增益取 1。为受光网格单元收集邻近波面的折射贡献，沿一轴保留各落点行的部分和，再沿另一轴汇集。中间结果需保留落点方向，直接做两次均值模糊会抹掉聚光。核对网格间隔、水深与光线偏移能否被邻域覆盖。固定相机施加一次冲击，再冻结波面移动相机，亮环应跟随水下位置。浅处检查是否过强。参见[两阶段聚光](https://github.com/dxu/wobble-fx/blob/f9404df33969db2523357747f20a4aa9a2c0207e/realistic-water/docs/wave-light.mjs#L3-L10)和[水深调制](https://github.com/dxu/wobble-fx/blob/f9404df33969db2523357747f20a4aa9a2c0207e/realistic-water/docs/pond.mjs#L330-L350)。

## 区分模拟、开关和预设

- 折射边界出现异常色带时，同时记录原位置与偏移位置的坐标、深度和场景颜色。命中前景就一起回退，重算水内路程。若原位置也无效，走无底或环境分支。用[前景判断与深度回退](https://github.com/wave-harmonic/crest/blob/03cad6837584918bfcc9c8cb54b8888b987178cc/crest/Assets/Crest/Crest/Shaders/OceanEmission.hlsl#L212-L251)和[场景空间检查](https://github.com/dxu/wobble-fx/blob/f9404df33969db2523357747f20a4aa9a2c0207e/realistic-water/docs/pond.mjs#L330-L336)对照，深度约定不同，容差不能照搬。
- 效果拆解保留三个量，分别是用户选择、当前依赖是否满足、实际混合权重。在[写实水面](https://github.com/dxu/wobble-fx/blob/f9404df33969db2523357747f20a4aa9a2c0207e/realistic-water/docs/breakdown.mjs#L99-L110)关闭透明时，让依赖透射的子项暂停生效并记住原值。恢复后检查原先关闭的子项仍关闭。暂停讲解时另查底层模拟是否在推进。
- 切预设时从默认表叠加新预设明确给出的值，保留显式的零。连续参数从实际显示值过渡，中途改选也从当前值起步。枚举和开关约定切换时点。比较稳态读数，检查减弱动态时的直达结果。可对照[过渡计算](https://github.com/dxu/wobble-fx/blob/f9404df33969db2523357747f20a4aa9a2c0207e/stylized-water/docs/tuning.mjs#L68-L92)。

**首次切换卡顿**　用同一组参数分别量首次切入和再次切入的耗时。若瓶颈是首次编译，可在空闲时用[小尺寸离屏绘制](https://github.com/dxu/wobble-fx/blob/f9404df33969db2523357747f20a4aa9a2c0207e/stylized-water/docs/scene.mjs#L53-L60)触发高频变体，保持材质开关、目标格式和采样配置与实际路径一致。恢复渲染目标和视口，不推进模拟。核对首屏成本、首次切换的最慢帧和峰值内存，收益不足就撤去预热。

**局部对照**　在 Wobble FX 的[风格化水面](https://dxu.github.io/wobble-fx/stylized-water/)选 [Ice 预设](https://github.com/dxu/wobble-fx/blob/f9404df33969db2523357747f20a4aa9a2c0207e/stylized-water/docs/looks.mjs#L140-L149)，保持流速和涌浪为零，避开移动物体与控件，在同一水域把波纹强度依次设为 0、1、0，每次等扰动平息后再点击同一点。2026-12-27 的 Windows 桌面实测仅中间一次出现新的局部飞溅。说明该例中背景流动与点击扰动可以分开控制。对照[扰动入口](https://github.com/dxu/wobble-fx/blob/f9404df33969db2523357747f20a4aa9a2c0207e/stylized-water/docs/pond.mjs#L110-L123)与[波动和漂移的时间处理](https://github.com/dxu/wobble-fx/blob/f9404df33969db2523357747f20a4aa9a2c0207e/stylized-water/docs/pond.mjs#L155-L160)。物体仍在运动，只判新事件。

## 可复查案例

Wobble FX 当前对照版本的[代码许可](https://github.com/dxu/wobble-fx/blob/f9404df33969db2523357747f20a4aa9a2c0207e/LICENSE#L1-L9)与[写实实验来源](https://github.com/dxu/wobble-fx/blob/f9404df33969db2523357747f20a4aa9a2c0207e/realistic-water/README.md#L59-L67)、[风格实验来源](https://github.com/dxu/wobble-fx/blob/f9404df33969db2523357747f20a4aa9a2c0207e/stylized-water/README.md#L92-L100)分开列出。迁移到布料或植被时，也可依次检查持续驱动、局部冲击与最终可见强度。

[Water Shader Lab 的水面合成](https://github.com/dxu/water-shader-lab/blob/cb4263e74511285fab2305c0a841e790d9e85ac6/docs/pond.mjs)与[效果拆解](https://github.com/dxu/water-shader-lab/blob/cb4263e74511285fab2305c0a841e790d9e85ac6/docs/breakdown.mjs)可用于对照分层思路。示例中的光纹、混合权重和交互范围经过场景调节。复用代码和素材前分别核清许可。
