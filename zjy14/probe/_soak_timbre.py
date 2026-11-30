"""对压测留下的 PCM 逐段算「像不像同一个角色」，给出音色漂移曲线。

输入：一个装满 wav 的目录（例如 `zjy13/logs/soak_pcm/`，由
`tools/soak_device.py --dump-pcm` 产生）。
参考：角色参考音频（默认爱莉希雅 `ref_elysia.wav`）。

输出：
  - 每段与参考的余弦相似度（campplus，与 CosyVoice 内部同一套 embedding）
  - 首次 / 末次 / 均值 / 极差（漂移幅度）
  - 线性斜率（每轮变化趋势，负值越大越说明越跑越不像）
  - JSON（便于贴进工作记录）

用法（WSL，CosyVoice 环境）：
  wsl -e bash -lc "source ~/cosyvoice-venv/bin/activate && \
    cd /mnt/d/xiangmudaima/zjy14 && \
    PYTHONPATH=. python probe/_soak_timbre.py --dir /mnt/d/xiangmudaima/zjy13/logs/soak_pcm"

判定口径（业界常用）：
  >0.85 同一人 / 0.70~0.85 很像 / 0.55~0.70 有相似性 / <0.55 不像
"""

from __future__ import annotations

import argparse
import json
import sys
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")

sys.path.insert(0, "/home/user/CosyVoice")
sys.path.insert(0, "/home/user/CosyVoice/third_party/Matcha-TTS")

import numpy as np  # noqa: E402
import onnxruntime  # noqa: E402
import torch  # noqa: E402
import torchaudio.compliance.kaldi as kaldi  # noqa: E402
from cosyvoice.utils.file_utils import load_wav  # noqa: E402

DEFAULT_MODEL = Path("/home/user/models/Fun-CosyVoice3-0.5B-2512")
DEFAULT_REF = Path(
    "/mnt/d/xiangmudaima/zjy13/server/characters/voices/elysia/ref_elysia.wav"
)


def build_session(model_dir: Path) -> onnxruntime.InferenceSession:
    opt = onnxruntime.SessionOptions()
    opt.graph_optimization_level = onnxruntime.GraphOptimizationLevel.ORT_ENABLE_ALL
    opt.intra_op_num_threads = 1
    return onnxruntime.InferenceSession(
        str(model_dir / "campplus.onnx"),
        sess_options=opt,
        providers=["CPUExecutionProvider"],
    )


def embed(session: onnxruntime.InferenceSession, wav: Path) -> np.ndarray:
    speech = load_wav(str(wav), 16000)
    feat = kaldi.fbank(speech, num_mel_bins=80, dither=0, sample_frequency=16000)
    feat = feat - feat.mean(dim=0, keepdim=True)
    out = session.run(
        None, {session.get_inputs()[0].name: feat.unsqueeze(dim=0).cpu().numpy()}
    )[0].flatten()
    vec = np.asarray(out, dtype=np.float64)
    norm = np.linalg.norm(vec)
    return vec / norm if norm else vec


def verdict(sim: float) -> str:
    if sim >= 0.85:
        return "同一人"
    if sim >= 0.70:
        return "很像"
    if sim >= 0.55:
        return "有相似性"
    return "不像"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True)
    ap.add_argument("--ref", default=str(DEFAULT_REF))
    ap.add_argument("--model", default=str(DEFAULT_MODEL))
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    folder = Path(args.dir)
    files = sorted(folder.glob("*.wav"))
    if not files:
        print(f"{folder} 下没有 wav", file=sys.stderr)
        return 2
    ref = Path(args.ref)
    if not ref.is_file():
        print(f"参考音频不存在: {ref}", file=sys.stderr)
        return 2

    session = build_session(Path(args.model))
    ref_vec = embed(session, ref)

    rows = []
    for path in files:
        try:
            sim = float(np.dot(embed(session, path), ref_vec))
        except Exception as exc:  # noqa: BLE001
            print(f"  {path.name}: 失败 {exc}")
            continue
        rows.append({"file": path.name, "sim": round(sim, 4), "verdict": verdict(sim)})

    if not rows:
        print("全部片段都算失败", file=sys.stderr)
        return 1

    sims = np.array([r["sim"] for r in rows], dtype=np.float64)
    idx = np.arange(len(sims), dtype=np.float64)
    slope = float(np.polyfit(idx, sims, 1)[0]) if len(sims) > 1 else 0.0
    summary = {
        "dir": str(folder),
        "ref": str(ref),
        "count": len(rows),
        "first": round(float(sims[0]), 4),
        "last": round(float(sims[-1]), 4),
        "mean": round(float(sims.mean()), 4),
        "min": round(float(sims.min()), 4),
        "max": round(float(sims.max()), 4),
        "drift": round(float(sims.max() - sims.min()), 4),
        "slope_per_round": round(slope, 5),
        "min_file": rows[int(sims.argmin())]["file"],
        "rows": rows,
    }

    print(f"参考 {ref.name}，{len(rows)} 段")
    print(f"{'片段':<18}{'相似度':>8}  {'判定'}")
    for r in rows:
        print(f"{r['file']:<18}{r['sim']:>8.4f}  {r['verdict']}")
    print("-" * 40)
    print(
        f"首次 {summary['first']:.4f} / 末次 {summary['last']:.4f} / "
        f"均值 {summary['mean']:.4f}"
    )
    print(
        f"极差 {summary['drift']:.4f} / 斜率 {summary['slope_per_round']:+.5f} 每轮 / "
        f"最低 {summary['min']:.4f}（{summary['min_file']}）"
    )

    if args.out:
        Path(args.out).write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"已写入 {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
