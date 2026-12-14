#!/usr/bin/env bash
# 一键准备 Linux/macOS 开发环境：创建 .venv、安装项目（可编辑）与依赖。
#
# 用法（在仓库根目录）：
#   ./scripts/bootstrap.sh
#   ./scripts/bootstrap.sh --dev   # 另装 PyInstaller
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

PYTHON="${PYTHON:-python3}"

if [ ! -x ".venv/bin/python" ]; then
    echo "创建虚拟环境：$ROOT/.venv"
    "$PYTHON" -m venv .venv
fi

.venv/bin/python -m pip install --upgrade pip setuptools wheel
.venv/bin/python -m pip install -e .

if [ "${1:-}" = "--dev" ]; then
    .venv/bin/python -m pip install -e ".[dev]"
fi

echo
echo "完成。测试：.venv/bin/python -m unittest discover -s tests -v"
echo "说明：模型/离线识别/测试可在 Linux 运行；实时截屏、全局热键、悬浮窗目前仅 Windows。"
