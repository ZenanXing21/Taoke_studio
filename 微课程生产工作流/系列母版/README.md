# 可编辑系列母版与静态样图

长期选用规则：认知、沟通、管理用浅绿 `soft_light`；实操、硬技能用深绿 `dark_practice`；同一学习任务兼有认知与实操（如“懂萃取”）可用左浅右深 `mixed_gradient`。根据具体内容选母版，不把整门课程固定为一种背景。渐变版目前只有配色示意图，实际 HTML 样图待渲染和审核；此前的 [自适应绿色试作](adaptive_green/README.md) 留作历史参考，正式调用以各风格的 `registry.json` 为准。

本目录有三套 **1920×1080 可编辑母版**，以各自版本清单的状态为准：

| 用途 | 静态样图 | 可编辑源 | 版本清单 |
|---|---|---|---|
| 认知、沟通、管理等软技能 | [浅色样图](soft_light/v1/sample.png) | [HTML](soft_light/v1/shell.html) · [CSS](soft_light/v1/theme.css) · [示例主体](soft_light/v1/demo-body.html) · [文字配置](soft_light/v1/reference-content.json) | [浅色 registry](soft_light/registry.json) |
| 实操、硬技能 | [深绿样图](dark_practice/v1/sample.png) | [HTML](dark_practice/v1/shell.html) · [CSS](dark_practice/v1/theme.css) · [示例主体](dark_practice/v1/demo-body.html) · [文字配置](dark_practice/v1/reference-content.json) | [深绿 registry](dark_practice/registry.json) |
| 认知与实操结合 | [渐变配色示意](mixed_gradient/v1/sample.png) | [HTML](mixed_gradient/v1/shell.html) · [CSS](mixed_gradient/v1/theme.css) · [示例主体](mixed_gradient/v1/demo-body.html) | [渐变 registry](mixed_gradient/registry.json)；仅示意图，尚不可批准或投入成片 |

此前根目录的 `v1` 和 `registry.json` 是旧“淘客”写法的历史候选，已标为 `superseded_unapproved`，不可调用。两套新样图均按用户 2026-12-02 的最新要求写“淘课 · AI落地官赋能营”，并使用已核对 SHA-256 的原色 Logo。浅色样图里的应届生人物仅作主体示例。

## 固定与可变

- 固定：1920×1080 画布、页眉和 Logo 的位置/字号/大小、分隔线、字幕区、配色与字体层级。同一集所有小节使用相同的 `episode_header`；主体主标题显示当前小节。
- 可变：小节标题、角色或软件界面、主体图解、字幕文字、动画时间轴和独立背景图。独立小节不含进度条。
- 整集拼接时才添加进度条，只展示本集小节标题，默认不带编号；标签与实际小节时间对应。
- 修改样图：用 `template-revise` 复制成待审新版本，编辑 HTML/CSS/示例内容，重新生成 PNG 并刷新哈希，交用户确认。旧版及其已制作片段保持原记录。

## 生成、修订、调用

从工作区根目录执行，`<风格>` 取 `soft_light`、`dark_practice` 或 `mixed_gradient`：

```powershell
python .\微课程生产工作流\系列母版\render_reference.py --html .\微课程生产工作流\系列母版\<风格>\v1\template.html --output .\微课程生产工作流\系列母版\<风格>\v1\sample.png
python .\微课程生产工作流\scripts\flow.py template-refresh --registry .\微课程生产工作流\系列母版\<风格>\registry.json --version v1
python .\微课程生产工作流\scripts\flow.py template-revise --registry .\微课程生产工作流\系列母版\<风格>\registry.json --from v1 --to v2
```

`render_reference.py` 用本机 Chrome 对实际 HTML/CSS 截图。预览 PNG 用来目视确认；视频引用可编辑 HTML/CSS 和原始 Logo，不能把整张样图贴成画面。`template-approve` 仅在用户明确批准对应样图后执行，必须记录批准依据。批准后：

```powershell
python .\微课程生产工作流\scripts\flow.py template-use --registry .\微课程生产工作流\系列母版\<风格>\registry.json --segment <片段目录>
python .\微课程生产工作流\scripts\flow.py template-compose --segment <片段目录> --scene 02制作工程/scene-v1.html --output 02制作工程/section-v1.html
```

`template-use` 复制已批准版本并绑定源文件/样图/资产指纹；`template-compose` 从锁定外框组合小节主体和字幕。场景源不能改页眉、页脚、Logo，也不能加入进度条。可选 `--scene-css` 和 `--motion-js`。修改场景时输出新版本文件。运行 `flow.py template-compare --reference <已批准样图.png> --frame <关键帧.png>` 或 `check --gate sample` 复查固定区域。

背景图可在[可视化母版编辑器](../可视化编辑器/README.md)直接选择、替换、移除，保存为新的待审母版版本；旧版保留。单个片段也可把图片放进片段目录，用 `template-compose --background-image 01输入/背景图.png` 单独替换：组合 HTML 将图片置于文字和图形下层，使用当前浅绿、深绿或渐变的半透明绿色遮罩，并在 `production-state.json` 记录图片路径与 SHA-256。换图后看实际关键帧，尤其检查文字和真实软件界面的对比度。背景图改变时固定区域像素对照不适用，检查程序会提示人工核对 Logo、页眉和字幕。若替换的是系列通用背景，应在编辑器中修订母版并重新审核，而非只改一个片段。

Logo 等精确几何用 HTML/SVG/CSS 管理，PNG 用于人工审图。人物、场景等位图可由已批准资产库复用；新生成图进入待审区，批准后才入库。
