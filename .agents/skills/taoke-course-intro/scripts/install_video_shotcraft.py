"""按用户已确认的 GitHub 来源安装项目级 video-shotcraft。"""

import argparse
from pathlib import Path
import shutil
import subprocess

REPO = 'https://github.com/Vincentwei1021/video-shotcraft.git'
REQUIRED = (
    'SKILL.md',
    'gallery/api/library.json',
    'references/shots/ui-entrance/bezier-source-converge-merge.md',
    'demos/ui-entrance/bezier-source-converge-merge/BezierSourceConvergeMerge.tsx',
)

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--project-root', required=True)
    args = parser.parse_args()
    target = Path(args.project_root).resolve() / '.agents/skills/video-shotcraft'
    if not target.exists():
        if not shutil.which('git'):
            raise SystemExit('未找到 Git，无法从用户指定的 GitHub 仓库安装 video-shotcraft')
        target.parent.mkdir(parents=True, exist_ok=True)
        result = subprocess.run(['git', 'clone', '--depth', '1', REPO, str(target)], check=False)
        if result.returncode:
            raise SystemExit('GitHub 安装失败；请检查仓库访问，不要假称 skill 已安装')
    missing = [p for p in REQUIRED if not (target/p).is_file()]
    if missing:
        raise SystemExit('video-shotcraft 文件不完整：'+', '.join(missing))
    commit = subprocess.run(['git', '-C', str(target), 'rev-parse', 'HEAD'],
                            capture_output=True, text=True, check=False)
    print('可用：', target)
    if commit.returncode == 0: print('提交：', commit.stdout.strip())
    print('请阅读：', target/'SKILL.md')

if __name__ == '__main__':
    main()
