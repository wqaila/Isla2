#!/usr/bin/env bash
set -euo pipefail
cd /mnt/d/xiangmudaima/zjy14
source /home/user/cosyvoice-venv/bin/activate
export PYTHONPATH=/mnt/d/xiangmudaima/zjy14
export ZJY14_DATA_DIR=/mnt/d/xiangmudaima/artifacts/testing/20261216-connected-r01/tts_data
export ZJY14_ENGINE=cosyvoice3
export ZJY14_PORT=50001
export ZJY14_TEXT_FRONTEND=wetext
exec python -m custom_voice.server
