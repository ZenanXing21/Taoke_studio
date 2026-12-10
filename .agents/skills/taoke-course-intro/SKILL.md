---
name: taoke-course-intro
description: 根据《AI 落地官赋能营》每集 PPT 与宣传海报，生成淘客环形扫描、双人牵手和流光成 Logo 的 8 秒片头，复用已确认的柔和演奏音轨。用于集数判定、3＋5 字标题、片头声音、关键帧审核与成片。
---

# 淘客微课片头复用

默认复用已确认的 8 秒 A3 环形扫描模板。开场扫描「从认知 → 走向业务落地」，人物出现后牵手、化成流光，最后落版。每集在深绿 16:9 底版上替换已审核的 `COURSE NN` 与两行标题，末帧作为 MP4 内嵌封面。

默认配置为 `visual_profile: a3_8s`、`sound: soft_performance`。`soft_performance` 固定读取用户确认的 v19「柔和演奏」原版 WAV `assets/intro_a3_soft_performance_8s.wav`，从第 0 帧使用整段。用 `sound: silent` 可生成同画面的无声版；经典 4.2 秒铃声版用 `visual_profile: classic_4_2s`、`sound: rising_bell`。[视觉与渲染](references/visual-and-render.md)列出两种版本的时间线和检查方式。

## 每集关口

1. **需求卡。** 先定位本集 PPTX 的准确版本、备注或定稿讲稿、采用的宣传海报、是否沿用本 skill 的 Logo 与样片、使用位置、声音选择和输出位置。沿用本会话已明确确认的选项；缺少会改变范围或内容的决定时，每轮集中问不超过 3 项，给可选答案。必要选择未答复前，只做文件与内容的只读检查。详情见 [内容与人工审核](references/content-and-approval.md)。
2. **海报归属与标题。** 读整份 PPT 和备注，运行 `scripts/extract_intro.py` 生成待审配置。默认海报为 `assets/poster.png` 与 `assets/poster_index.json`；新海报须另建索引并核对来源。正式课程先匹配海报阶段和条目，再提议两位集号；经用户确认的 `00` 开营导览记录为海报课程前导览，见[内容与人工审核](references/content-and-approval.md)。PPT 文件名和首页编号只是旁证。标题第一行恰好 3 个汉字、第二行恰好 5 个汉字，语义来自本集 PPT 或已确认讲稿。
3. **人工审核 A。** 给用户海报版本、阶段／条目、PPT 页码证据、拟显示 `COURSE NN`、两行标题与理由。等用户明确选择或改写后，才将配置设为 `approved` 并记录 `human_approval_evidence`。上一集的批准不能跨集使用。审核 A 前不生成关键帧或 MP4。
4. **选用画面模板。** 常规新集直接使用内置 A3 底版和柔和演奏音轨。用户要求重新设计动效时，按 [视觉与渲染](references/visual-and-render.md) 用 video-shotcraft 的对应镜头卡设计，并重新核对音画落点。
5. **人工审核 B。** `render_intro.py --check` 通过后用 `--frames-only` 生成七帧，至少展示牵手、流光、Logo 成形、标题落定。若用户只要关键帧，到此停止。当前关键帧版本获明确确认后，记录 `keyframe_approval_evidence` 与 `keyframe_approved_stem`，才渲染 MP4。
6. **交付。** 默认版核对 8.000 秒、240 帧、30 fps、1920×1080、H.264/yuv420p、AAC 立体声、完整解码及内嵌封面与末帧一致。对照固定音轨检查起点、牵手、流光和标题落版。保存源 PPT 指纹、海报版本与条目、两次审核记录、配置、关键帧、制作源和 MP4。新版使用新的输出文件名。

## 资源

- `scripts/extract_intro.py`：只读提取 PPT 全文、备注和海报候选，输出待审 JSON。
- `scripts/render_intro.py`：固定视觉模板；拒绝未获审核、源文件或品牌素材指纹变化的配置。
- `assets/poster_index.json`：当前海报 3 阶段、14 条；每阶段从 1 编号。
- `assets/logo.png`：原始企业 Logo；`assets/NotoSansSC.ttf`：固定字体。
- `assets/intro_a3_plate_8s.mp4` 和 `assets/intro_a3_soft_performance_8s.wav`：默认画面底版与固定音轨。
- `assets/COURSE_01_sample.mp4` 和 `assets/intro_bell_3s.wav`：经典 4.2 秒版的画面参考与铃声。
