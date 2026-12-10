# Explainer Video Skills 在微课程中的调用

来源：[iart-ai/explainer-video-skills](https://github.com/iart-ai/explainer-video-skills)（MIT）。本工作流随包保存了 2026-12-03 读取的 [explainer-video](explainer-upstream/explainer-video/SKILL.md)、[diagram-animation](explainer-upstream/diagram-animation/SKILL.md)、[whiteboard-animation](explainer-upstream/whiteboard-animation/SKILL.md)、[isometric-animation](explainer-upstream/isometric-animation/SKILL.md) 源文及其参考文件，离线制作也能读取。制作 `html_motion` 视频的分镜、代码动画或转场时调用相应技能的画面方法，并按本文件接入当前流程。上游更新先核对差异，再修订随包版本和适配规则。

## 调用顺序

1. 读取已确认口播、按正式声音校准且听看过的 SRT、用户确定的镜头细粒度、系列品牌规则和正式资产索引。逐个教学转折写出学员应理解的变化，按 `role_id`、主题、场景、道具、图形和风格检索已有批准资产，记录选中 ID、SHA-256 或不适用原因。为每个镜头选择主要表达手段：业务动作可用已批准人物/情境，抽象关系可用原创 SVG/MG；由内容决定。
2. 读取随包 `explainer-video`，用“每场一个学习动作、每句口播有对应画面、镜头节奏服务理解”检查分镜。沿用已确认教师口播和真实语速；上游的短片时长、英文词速、营销叙事比例和 CTA 只在用户明确要宣传短片时采用。
3. 流程、因果、数据关系需要逐步解释时读取 `diagram-animation`；手绘过程本身有教学价值时读取 `whiteboard-animation`；层级或空间结构必须靠深度表达时读取 `isometric-animation`。MG 主导片段须在分镜写出逐步显现、连接流动、当前项强调及转场承接的具体动作，并制作足以判断运动节奏的预览；正式库中的人物、场景和业务物件用于能补足业务情境的镜头。
4. 在语义分镜中记录所用上游技能、资产 ID、口播锚点、入场/强调/退场动作和转场理由。代码图形或新素材若可跨片段复用，按资产库规则保存源文件、用途、版本与指纹；新人物、场景和风格候选仍走用户审核。
5. 用户批准完整分镜后制作画面。内部关键帧和必要短样片逐场核对“口播含义—人物/业务动作—图解揭示—转场”是否一致，并检查已登记角色是否真的入画。任何从上游借用的效果都须在当前品牌外框、字幕留白和实际 MP4 中验证。

## `html_seek` 实现边界

当前输出仍是 HTML/SVG/CSS + `window.__hf.seek(t)` + 离屏浏览器 + FFmpeg。把上游示例里的 GSAP 时间线、CSS transition、`requestAnimationFrame` 或 Remotion 帧值写法转换为由实测音频时间 `t` 直接计算的状态；反复 seek 同一时间必须得到同一帧。SVG 路径绘制可用 `stroke-dashoffset = length × (1 - progress(t))`；数值增长、透明度、位移与遮罩也由 `progress(t)` 计算。不要为了调用上游技能另起一个渲染引擎或重做正式配音。

图解采用随口播逐步显现、当前步骤清晰强调的原则；节点、连接和标签的顺序须适合具体教学关系，不机械套用示例。白板和等距效果只用于有教学理由的局部镜头，不替代已经确认的人物情境。转场要承接前后教学动作，例如“客户提出需求→执行者拆解任务”可让同一业务物件跨镜头移动；每个转场在边界前后抽帧检查主体、字幕和页眉。

## 调用失败时

随包源码已足够调用画面方法；若某份源码缺失，记录未加载项并按本文件完成相应检查。上游仓库的辅助脚本未随包安装，实际检查使用本项目 `flow.py check` 与人工验收。
