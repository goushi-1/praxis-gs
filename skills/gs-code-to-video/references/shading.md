# 着色器镜头与输出

## 先定位效果应当附着在哪里

以一个绕行发光弧面的镜头为例，先锁曝光，单看几何轮廓、弧面深度与运动。表面划痕用局部坐标，穿过景物的雾用统一世界空间，镜头眩光用屏幕坐标。相机横移时检查近处遮住远处的边缘。需要侧面厚度或真实遮挡时，用几何、深度或射线交点恢复空间关系。

Three.js 的 WebGL 路径可用 ShaderMaterial 传入相机、实际渲染目标像素尺寸和按帧计算的时间。WebGPU 路径按当前版本核对节点材质、TSL 与后处理接口。避免把 WebGL 专用的着色器片段直接移植到另一后端。

下例是 WebGL 片元阶段的局部弧线边缘处理。传入同一平面内的坐标、半径与线条半宽。返回线性遮罩，交给后续着色。用于程序化图形时，调用前先按输出宽高比校正坐标。

```glsl
float ringMask(vec2 p, float radius, float halfWidth) {
    float d = length(p) - radius;
    float aa = max(0.5 * fwidth(d), 1e-6);
    return 1.0 - smoothstep(-aa, aa, abs(d) - halfWidth);
}
```

在具有屏幕导数的片元阶段统一执行，避免在像素间不同的分支里求导。该处理可缓解轮廓锯齿。亚像素细线和快速移动还要检查时间采样。体积光用深度限制积分距离，对照前景遮挡检查光晕穿透。

## 让调色只发生在预期位置

1. 分开处理颜色与数据。按来源给颜色贴图设置色彩空间，法线、深度和粗糙度保持数据语义。线性空间里混光，保留高光余量。
2. 以 WebGL 的 EffectComposer 为例，先输出场景，在合适的线性缓冲做辉光、景深等，再用 OutputPass 完成显示映射。若某个抗锯齿步骤明确要求 sRGB 输入，例如 FXAA，就排到转换后。直出屏幕的自定义着色器另查是否已经应用色调映射与颜色转换，防止重复。
3. 若交给其他软件做线性合成，约定中间格式、传递函数和透明通道，显示变换留在最终输出。导出后用黑白两种背景看透明边，核对预乘和直通 Alpha。网页预览和视频编码分别核对范围、原色、矩阵与传递函数。
4. 只改变一个参数，保留同一时刻的对照。关闭辉光后失去主体轮廓，先修几何、材质与主光。只在移动时闪，检查着色器频率、纹理缩小过滤、几何细节切换和时间历史。只在编码后出现色带，再查量化与编码设置。

## 录帧及复现

- 按帧索引更新相机和 uniform，等待纹理与字体就绪后再绘制。显示刷新与离线取帧分开。缩放画布时同时更新渲染目标、相机投影与像素步长。
- 检查 GPU 回读的行方向、像素格式、行对齐和透明度。以四角不同色块、灰阶、半透明细线跑一遍完整输出。后处理使用历史帧时，切镜头或跳帧需重置历史并预热。
- 构图检查用整幅画面，闪烁检查用原速短片，颜色检查用原始像素和解码结果。比较中间帧单独渲染和连续播放到该帧的结果，必要时限定误差并说明来源。

上游参考包括 [Three.js ShaderMaterial](https://threejs.org/docs/pages/ShaderMaterial.html)、[OutputPass](https://threejs.org/docs/pages/OutputPass.html)、[Three.js Shaders](https://github.com/CloudAI-X/threejs-skills/blob/main/skills/threejs-shaders/SKILL.md) 与 [Three.js Postprocessing](https://github.com/CloudAI-X/threejs-skills/blob/main/skills/threejs-postprocessing/SKILL.md)。第三方示例应与工程实际版本核对。
