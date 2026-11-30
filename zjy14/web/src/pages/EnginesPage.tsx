/** TTS 引擎：zjy13 自带引擎（:50000）与 zjy14 引擎升级（:50001）。
 *
 * 两个引擎都由 zjy13 的管理 API 统一代理（`/tts` → :8766），
 * 页面只跟一个后端对话；引擎没起来时能拿到可读的启动命令。
 */

import { useEffect, useMemo, useRef, useState } from "react";
import { describeError } from "../api/client";
import { ttsApi, type SynthResult } from "../api/tts";
import { Alert, Badge, Card, Empty, ErrorBox, Loading, Metric, PageHead } from "../components/ui";
import { useAsync } from "../hooks/useAsync";

const DEFAULT_TEXT = "你好呀，舰长。今天也一起加油吧！";

export default function EnginesPage() {
  const { data, loading, error, reload } = useAsync(() => ttsApi.engines(), []);
  const [engine, setEngine] = useState("");
  const [voice, setVoice] = useState("");
  const [speed, setSpeed] = useState(1.0);
  const [text, setText] = useState(DEFAULT_TEXT);
  const [busy, setBusy] = useState(false);
  const [synthError, setSynthError] = useState<string | null>(null);
  const [startHint, setStartHint] = useState<string | null>(null);
  const [result, setResult] = useState<SynthResult | null>(null);
  const [copied, setCopied] = useState<string | null>(null);
  const audioUrl = useRef<string | null>(null);

  const engines = data?.engines ?? [];
  const activeEngine = useMemo(() => {
    if (engine && engines.some((e) => e.id === engine)) return engine;
    const preferred = engines.find((e) => e.id === "zjy14" && e.ok);
    if (preferred) return preferred.id;
    const firstOk = engines.find((e) => e.ok);
    return firstOk?.id ?? data?.default ?? "";
  }, [engine, engines, data]);

  const activeInfo = engines.find((e) => e.id === activeEngine);
  const voices = activeInfo?.voices?.length ? activeInfo.voices : ["elysia"];
  const activeVoice = voices.includes(voice) ? voice : voices[0];

  useEffect(() => {
    return () => {
      if (audioUrl.current) URL.revokeObjectURL(audioUrl.current);
    };
  }, []);

  async function handleSynthesize() {
    if (!text.trim() || !activeEngine) return;
    setBusy(true);
    setSynthError(null);
    setStartHint(null);
    try {
      const next = await ttsApi.synthesize(text, activeEngine, {
        voiceId: activeVoice,
        speed,
      });
      if (audioUrl.current) URL.revokeObjectURL(audioUrl.current);
      audioUrl.current = next.url;
      setResult(next);
    } catch (exc) {
      const err = exc as { startHint?: string };
      setSynthError(describeError(exc));
      setStartHint(err.startHint ?? null);
    } finally {
      setBusy(false);
    }
  }

  async function copy(textValue: string, tag: string) {
    try {
      await navigator.clipboard?.writeText(textValue);
      setCopied(tag);
      window.setTimeout(() => setCopied(null), 1500);
    } catch {
      setCopied(null);
    }
  }

  return (
    <>
      <PageHead
        title="语音引擎"
        desc="zjy13 自带引擎（:50000）与 zjy14 引擎升级（:50001）。状态与试听由 zjy13 管理 API 统一代理。"
      />

      {error && <ErrorBox message={error} />}

      <Card
        title="引擎状态"
        actions={
          <button className="ghost" onClick={() => void reload()} disabled={loading}>
            {loading ? "刷新中…" : "刷新"}
          </button>
        }
      >
        {loading && engines.length === 0 ? (
          <Loading text="探测引擎" />
        ) : engines.length === 0 ? (
          <Empty>没有可用的引擎配置。</Empty>
        ) : (
          <div className="grid grid-2">
            {engines.map((info) => (
              <div
                key={info.id}
                style={{
                  border: "1px solid rgba(255,255,255,0.08)",
                  borderRadius: 10,
                  padding: 14,
                }}
              >
                <div
                  style={{
                    display: "flex",
                    justifyContent: "space-between",
                    alignItems: "center",
                    marginBottom: 8,
                  }}
                >
                  <strong>{info.label}</strong>
                  {info.ok ? (
                    <Badge kind="ok">在线</Badge>
                  ) : (
                    <Badge kind="err">离线</Badge>
                  )}
                </div>
                <div className="hint" style={{ marginBottom: 8 }}>
                  {info.base_url}
                </div>
                <div className="grid grid-4">
                  <Metric label="引擎" value={info.engine || "—"} />
                  <Metric label="设备" value={info.device || "—"} />
                  <Metric
                    label="健康延迟"
                    value={info.latency_ms != null ? `${info.latency_ms}ms` : "—"}
                  />
                  <Metric label="音色数" value={info.voices.length || "—"} />
                </div>
                {info.error && (
                  <div className="hint" style={{ marginTop: 8, color: "#e08080" }}>
                    {info.error}
                  </div>
                )}
                {!info.ok && info.start_hint && (
                  <div style={{ marginTop: 8 }}>
                    <div className="hint">启动命令（复制到 PowerShell/WSL 执行）：</div>
                    <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
                      <code className="mono" style={{ fontSize: 11 }}>
                        {info.start_hint}
                      </code>
                      <button
                        className="ghost"
                        onClick={() => void copy(info.start_hint, info.id)}
                      >
                        {copied === info.id ? "已复制" : "复制"}
                      </button>
                    </div>
                  </div>
                )}
              </div>
            ))}
          </div>
        )}
      </Card>

      <Card title="合成试听">
        <div style={{ display: "flex", flexWrap: "wrap", gap: 12 }}>
          <div className="field" style={{ minWidth: 220 }}>
            <label>引擎</label>
            <select value={activeEngine} onChange={(e) => setEngine(e.target.value)}>
              {engines.map((info) => (
                <option key={info.id} value={info.id}>
                  {info.label}
                  {info.ok ? "" : "（离线）"}
                </option>
              ))}
            </select>
          </div>
          <div className="field" style={{ minWidth: 160 }}>
            <label>音色</label>
            <select value={activeVoice} onChange={(e) => setVoice(e.target.value)}>
              {voices.map((name) => (
                <option key={name} value={name}>
                  {name}
                </option>
              ))}
            </select>
          </div>
          <div className="field" style={{ minWidth: 140 }}>
            <label>语速 {speed.toFixed(2)}×</label>
            <input
              type="range"
              min={0.5}
              max={2}
              step={0.05}
              value={speed}
              onChange={(e) => setSpeed(Number(e.target.value))}
            />
          </div>
        </div>

        <div className="field" style={{ marginTop: 10 }}>
          <label>文本</label>
          <textarea
            rows={3}
            value={text}
            onChange={(e) => setText(e.target.value)}
            placeholder="输入要合成的文本"
          />
        </div>

        <div style={{ display: "flex", gap: 12, alignItems: "center", marginTop: 10 }}>
          <button onClick={() => void handleSynthesize()} disabled={busy || !activeEngine}>
            {busy ? "合成中…" : "合成试听"}
          </button>
          <span className="hint">
            两个引擎都返回 WAV；zjy14（:50001）是当前生产默认，zjy13（:50000）是原引擎。
          </span>
        </div>

        {synthError && (
          <>
            <ErrorBox message={synthError} />
            {startHint && (
              <Alert kind="warn">
                引擎未启动。启动命令：
                <code className="mono" style={{ marginLeft: 8 }}>
                  {startHint}
                </code>
              </Alert>
            )}
          </>
        )}

        {result && (
          <div style={{ marginTop: 12 }}>
            <audio controls autoPlay src={result.url} style={{ width: "100%" }} />
            <div className="hint" style={{ marginTop: 6 }}>
              引擎 {result.engine} · 代理端到端 {result.elapsedMs ?? "—"}ms ·{" "}
              {(result.blob.size / 1024).toFixed(1)} KB
            </div>
          </div>
        )}
      </Card>

      <Alert kind="info">
        合成走 zjy13 管理 API 的 <span className="mono">/api/tts/synthesize</span>，
        浏览器不需要直接访问 50000/50001。引擎进程仍需在 WSL/PowerShell 里启动：
        Python 进程树无法拉起 WSL 进程（4.13.x 实测）。
      </Alert>
    </>
  );
}
