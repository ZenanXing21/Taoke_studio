# 可迁移工具包与跨环境验证

需要把skill或制作工程交给其他人、换电脑运行、统一环境检查时，使用随技能附带的 [工具包](../assets/portable-kit/使用说明.md)。可执行代码、固定版本依赖锁文件、中文字体、3秒技术样例和跨平台CI配置均在 `assets/portable-kit`。

## 使用

接收方安装独立Node.js 24 LTS，在工具包目录依次运行 `npm ci`、`npm run setup`、`npm run doctor`、`npm run smoke`。正常渲染用 `node cli.mjs render 项目/project.json 新输出目录`。项目配置示例见 [project.json](../assets/portable-kit/examples/smoke/project.json)。工具包项目配置只负责渲染，不替代课程的production-state审核记录。

## 约束

- 只有HTML/SVG路线使用此跨平台运行层；PPT/WPS录制仍按具体系统单独验证。
- 制作目录内保存音频、SRT、图片和合法分发字体，使用相对路径，HTML实现 `window.__hf.seek(t)`；不引入个人路径、系统专属字体、硬件专属编码器或外部CDN。
- 音频指纹绑定本片段，先核对已审核正文才生成配置；仅指纹一致不能证明语义一致。HTML内字幕必须与SRT一致，工具不自动修正文案和时序。
- 样例测试音不作为正式课程音频。运行成功、抽帧审查、人工试听分别记录。
- 共享整个skill目录即可包含工具包源码；不复制node_modules或当前机器浏览器缓存，接收环境按锁文件安装。背景参考仅制作对应课程时读取。
- 交付时注明支持状态：当前系统实测、同系统独立目录重装、其他平台CI待运行分别列明。未取得对应平台报告时不得声称Windows/Linux已验证。
- CI配置位于工具包 `.github/workflows`，需要运行时由使用者把工具包作为仓库根目录；不擅自上传课程素材或发起远程服务。
