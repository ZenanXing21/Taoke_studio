# 视觉与渲染

## 默认 8 秒 A3 片头

`visual_profile: a3_8s` 使用 `assets/intro_a3_plate_8s.mp4`，即已确认的 A3 环形扫描与落版底版，预留集号和两行标题。`scripts/a3_intro.py` 按原扫描入场补入已审文字。末帧取自实际 240 帧成片并嵌为封面。

`sound: soft_performance` 固定使用 `assets/intro_a3_soft_performance_8s.wav`。素材是用户于 2026-12-04 选定的 v19「B 版 · 柔和演奏」原始 48 kHz、16-bit、双声道 WAV。渲染脚本核对 WAV 与画面底版的 SHA-256，然后从 0.000 秒接入完整 8.000 秒音轨，编码 AAC 时保持原时长、响度及时间线。

| 时间 | 画面与声音 |
|---|---|
| 0–1.2 秒 | 原有开场扫音过渡到电钢琴起句，扫描逐步揭示「从认知 → 走向业务落地」 |
| 2.3–4.8 秒 | 字幕收走、轨道分流、双人出现并靠近，拨弦与低音接住乐句 |
| 4.84 秒 | 牵手脉冲对应柔和低音触点 |
| 5.1–6.1 秒 | 扫音随流光收束、飞行和 Logo 初显过渡 |
| 6.33 秒左右 | 标题开始落版，C 大三和弦自然收尾 |

以 `sound: silent` 渲染同一套 8 秒画面时，保留 `visual_profile: a3_8s`。要复用经典铃声版，请使用 `visual_profile: classic_4_2s`、`sound: rising_bell`。若用户明确要求重做画面或声音，先确认新时间线再配音。

## 经典 4.2 秒动效基准

先看 `assets/COURSE_01_sample.mp4`。固定 126 帧、30 fps：

- 0–1.1 秒：左空心／右实心小人从两侧沿弧线靠近，牵手为首个重音。
- 1.3–2.1 秒：人物缩小、汇为流光并飞向右侧。
- 2.1–2.7 秒：流光填充成原始企业 Logo，退去光效后保留 Logo 原图。
- 2.6–3.2 秒：顶部课程名、编号、3＋5 字标题和底部短句顺次出现；最后约 1 秒完整停留。

使用 video-shotcraft 的**单镜头／单动效**路线。确认 Gallery 中 `bezier-source-converge-merge` 的卡名及 style key，再读 `references/shots/ui-entrance/bezier-source-converge-merge.md` 和 `demos/ui-entrance/bezier-source-converge-merge/BezierSourceConvergeMerge.tsx`。只借用加减速汇聚、三段式缩小与收束的运动语法；画面人物、文字、背景和 Logo 由本 skill 提供。不要换成该技能的演示品牌。

## 经典版上行铃声音画表

`sound: rising_bell` 使用已确认的 `assets/intro_bell_3s.wav`（3.000 秒，Do–Mi–Sol–Do）；`scripts/intro_bell.py` 是其合成源，`render_intro.py` 核对资产指纹后接入音轨。四个音按近似均匀的音乐节拍排列，间隔 0.72、0.76、0.78 秒，最后一音清脆明亮地落在 Logo 与标题出现时。画面时序改动时，同步调整音符起点并重新审核音画。

确认依据：2026-12-03 用户试听 `COURSE_00_片头_v04_自然节奏清脆高音_候选.mp4` 后回复“我觉得不错”，并要求将音频包含进本 skill。

| 音符 | 起点 | 对应画面 |
|---|---:|---|
| Do（C5） | 0.28 秒 | 双人靠近，轻柔起音 |
| Mi（E5） | 1.00 秒 | 两人牵手触点 |
| Sol（G5） | 1.76 秒 | 人物收束成向右飞行的流光 |
| 高 Do（C6） | 2.54 秒 | Logo 成形，课程名与标题开始落版 |

前三音较柔和、尾音短；末尾高 Do 的敲击更清晰、泛音更明亮。2.89–3.00 秒淡出；3 秒片头可直接使用这段声音。4.2 秒模板在末尾留约 1.2 秒安静的完整标题画面。验收时检查 MP4 实际音频起点；若 AAC 输出音轨偏移明显，按 video-shotcraft 的 sound-design 方法实测补偿。

## 命令

PowerShell 示例；`<skill目录>`、PPT 和输出路径都替换为实际绝对路径：

```powershell
python '<skill目录>/scripts/extract_intro.py' --pptx '<本集.pptx>' --out '<工作目录>/intro_pending_v01.json'
```

若用户批准了新版海报索引，在提取命令加 `--catalog '<新版索引.json>'`。读输出中的所有 `evidence.slides` 和备注，完成人工审核 A；提取脚本只读且不会自动批准。

审核 A 后编辑配置，再检查与生成关键帧：

```powershell
python '<skill目录>/scripts/render_intro.py' --config '<工作目录>/intro_approved_v01.json' --check
python '<skill目录>/scripts/render_intro.py' --config '<工作目录>/intro_approved_v01.json' --frames-only --out '<工作目录>/COURSE_NN_片头_v01.mp4'
```

默认版七帧编号为 013、101、145、167、187、211、239。经典版为 000、034、046、061、076、094、125。`--frames-only` 只写 PNG，已有帧图不会覆盖。人工审核 B 通过后，在配置写入审核依据和 `keyframe_approved_stem`，再使用同一个 `--out` 路径渲染：

```powershell
python '<skill目录>/scripts/render_intro.py' --config '<工作目录>/intro_approved_v01.json' --out '<工作目录>/COURSE_NN_片头_v01.mp4'
```

需要 Python 3、Pillow、FFmpeg 和 FFprobe。默认版在 1920×1080 上合成，经典版从 960×540 放大到 1920×1080。内容修改后提高文件版本号，保留已审核的配置和帧图。

## 成片核对

用 FFprobe 核对 30 fps、1920×1080、H.264/yuv420p；默认版核对 8.000 秒、240 帧和 AAC 立体声，经典版核对 4.200 秒和 126 帧。用 FFmpeg 完整解码，检查 Logo、文案、动作顺序和末尾停留。默认版对比相同 WAV 用同一 AAC 设置的音轨，确认封面取自主视频末帧。用户要求另配声音时，按 video-shotcraft 的声音设计方法单独验收。
