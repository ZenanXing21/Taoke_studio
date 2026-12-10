# 自适应绿色试作 · 历史参考

长期生产工作流已改用 [系列母版总入口](../README.md) 和 `soft_light`、`dark_practice`、`mixed_gradient` 三套版本清单。本目录保留先前配色试作与示意图，不作为正式 `template-use` 的母版来源。

这是淘课微课程的 **HTML/CSS 可编辑画面母版**，用于 `html_motion` 路线的静态审核和后续代码动画。尚未获用户确认，不能替代已批准的浅绿母版，也不能直接投入正式成片。

## 背景选择

编辑 `v1/background-config.json` 后运行 `python build.py`。`background_mode` 可填 `auto`、`light`、`dark`、`gradient`；`content_type` 可填 `cognition`、`practice`、`mixed`。`auto` 的映射：认知/沟通/管理 → 浅绿；软件操作/实操/硬技能 → 深绿；兼有认知与实操 → 左浅绿到右深绿。内容标签由制作者核对教学任务后填写，不靠标题关键词猜测。当前“懂萃取”示例同时包含认知和实操，默认选渐变。

`background_image` 可填相对 `adaptive_green` 目录的图片路径，例如 `v1/assets/my-background.png`，留空则用纯 CSS 底色。生成时图片复制到 `v1/assets/background.*`，位于独立底层；文字、Logo、图形仍是 HTML/CSS 对象。更换图片后重新生成和审图。图片上会保留半透明绿色遮罩以维持文字对比度；仍须目视检查可读性。

`python build.py --mode light|dark|gradient --output v1/preview-*.html` 可单独生成三种预览。正式内容请替换 `v1/demo-body.html` 和配置中的页眉、字幕，不把示例文案带入成片。

三种配色示意图：`v1/sample-light.png`、`v1/sample-dark.png`、`v1/sample-gradient.png`。它们由本地绘图脚本生成，用于快速比较配色；正式启用前仍需在实际 HTML 渲染环境中检查字体、图片和位置。
