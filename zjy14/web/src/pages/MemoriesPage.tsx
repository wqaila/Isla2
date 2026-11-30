/** 记忆与成本：zjy13 长期记忆 + 每轮 token 用量。
 *
 * 数据来自 zjy13 的管理端口（默认 127.0.0.1:8766），不是 zjy14 自己的 API：
 * 记忆是设备侧的数据，zjy14 只是 TTS 引擎。
 *
 * 本页只做「看 + 删」：
 *   - 列出/检索某台设备的长期记忆，可按层筛选；
 *   - 软删除（后端保留版本，可恢复）；
 *   - 展示最近 N 天的 token 用量与估算费用。
 * 不提供手工新增 —— 记忆应由对话提取，人工编造会污染检索。
 */

import { useState } from "react";
import { describeError } from "../api/client";
import { memoryApi, type MemoryRecord } from "../api/memory";
import {
  Alert,
  Badge,
  Card,
  Empty,
  ErrorBox,
  Loading,
  Metric,
  PageHead,
} from "../components/ui";
import { useAsync } from "../hooks/useAsync";

const LAYERS: { value: string; label: string }[] = [
  { value: "", label: "全部层" },
  { value: "preference", label: "偏好" },
  { value: "relationship", label: "关系" },
  { value: "experience", label: "经历" },
  { value: "fact", label: "事实" },
];

const LAYER_META: Record<
  string,
  { label: string; kind: "ok" | "warn" | "err" | "dim" }
> = {
  preference: { label: "偏好", kind: "ok" },
  relationship: { label: "关系", kind: "warn" },
  experience: { label: "经历", kind: "dim" },
  fact: { label: "事实", kind: "dim" },
};

function layerMeta(layer: string) {
  return LAYER_META[layer] ?? { label: layer || "未知", kind: "dim" as const };
}

function fmtTime(epoch: number): string {
  if (!epoch) return "—";
  const d = new Date(epoch * 1000);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getMonth() + 1}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function fmtNumber(n: number): string {
  return n.toLocaleString("zh-CN");
}

export default function MemoriesPage() {
  const [device, setDevice] = useState("ai-pet-badge");
  const [layer, setLayer] = useState("");
  const [queryInput, setQueryInput] = useState("");
  const [query, setQuery] = useState("");
  const [includeDeleted, setIncludeDeleted] = useState(false);
  const [days, setDays] = useState(7);
  const [deleting, setDeleting] = useState<number | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const listState = useAsync(
    () =>
      memoryApi.list(device, {
        layer: layer || undefined,
        query: query || undefined,
        includeDeleted,
      }),
    [device, layer, query, includeDeleted],
  );
  const statsState = useAsync(() => memoryApi.stats(device), [device]);
  const usageState = useAsync(() => memoryApi.usage(device, days), [device, days]);

  const stats = statsState.data;
  const usage = usageState.data;
  const records = listState.data?.memories ?? [];

  async function handleDelete(record: MemoryRecord) {
    if (!window.confirm(`删除这条记忆？\n\n${record.content}`)) return;
    setDeleting(record.id);
    setActionError(null);
    try {
      await memoryApi.remove(device, record.id);
      listState.reload();
      statsState.reload();
    } catch (exc) {
      setActionError(describeError(exc));
    } finally {
      setDeleting(null);
    }
  }

  return (
    <>
      <PageHead
        title="记忆与成本"
        desc="长期记忆由 zjy13 从对话中提取；这里可以检索、按层筛选与软删除。数据源为 zjy13 管理端口 :8766。"
      />

      <Card>
        <div
          style={{
            display: "flex",
            flexWrap: "wrap",
            gap: 12,
            alignItems: "flex-end",
          }}
        >
          <div className="field" style={{ minWidth: 200 }}>
            <label>设备 ID</label>
            <input
              value={device}
              onChange={(e) => setDevice(e.target.value.trim())}
              placeholder="ai-pet-badge"
            />
          </div>
          <div className="field">
            <label>记忆层</label>
            <select value={layer} onChange={(e) => setLayer(e.target.value)}>
              {LAYERS.map((item) => (
                <option key={item.value} value={item.value}>
                  {item.label}
                </option>
              ))}
            </select>
          </div>
          <div className="field" style={{ minWidth: 240, flex: 1 }}>
            <label>检索</label>
            <input
              value={queryInput}
              onChange={(e) => setQueryInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") setQuery(queryInput.trim());
              }}
              placeholder="输入关键词后回车（如「猫」「团子」）"
            />
          </div>
          <button onClick={() => setQuery(queryInput.trim())}>检索</button>
          <button
            className="ghost"
            onClick={() => {
              setQueryInput("");
              setQuery("");
              setLayer("");
              setIncludeDeleted(false);
              listState.reload();
              statsState.reload();
              usageState.reload();
            }}
          >
            重置
          </button>
        </div>

        <div style={{ display: "flex", gap: 16, marginTop: 10, alignItems: "center" }}>
          <label style={{ display: "flex", alignItems: "center", gap: 6 }}>
            <input
              type="checkbox"
              checked={includeDeleted}
              onChange={(e) => setIncludeDeleted(e.target.checked)}
            />
            包含已删除/已覆盖
          </label>
          <span className="hint">
            删除是软删除：保留版本记录，可由管理员在库里恢复。
          </span>
        </div>
      </Card>

      {actionError && <ErrorBox message={actionError} />}
      {listState.error && <ErrorBox message={listState.error} />}

      <div className="grid grid-4">
        <Card title="有效记忆">
          <Metric label="条数" value={stats ? fmtNumber(stats.active) : "—"} />
        </Card>
        <Card title="总记忆">
          <Metric label="含已覆盖/已删除" value={stats ? fmtNumber(stats.total) : "—"} />
        </Card>
        <Card title="已覆盖">
          <Metric
            label="同主题被新值替换"
            value={stats ? fmtNumber(stats.superseded) : "—"}
            hint="旧值保留在 memory_versions"
          />
        </Card>
        <Card title="已删除">
          <Metric label="软删除" value={stats ? fmtNumber(stats.deleted) : "—"} />
        </Card>
      </div>

      <Card
        title={`记忆列表${listState.data ? `（${listState.data.count} 条）` : ""}`}
        actions={
          listState.loading ? (
            <span className="hint">加载中…</span>
          ) : (
            <button className="ghost" onClick={() => void listState.reload()}>
              刷新
            </button>
          )
        }
      >
        {listState.loading && !listState.data ? (
          <Loading text="读取记忆" />
        ) : records.length === 0 ? (
          <Empty>
            {query
              ? `没有命中「${query}」的记忆。`
              : "还没有长期记忆。先和板子聊几句，说「我喜欢…」「我是…」「记住…」就会自动提取。"}
          </Empty>
        ) : (
          <table>
            <thead>
              <tr>
                <th style={{ width: 50 }}>ID</th>
                <th style={{ width: 70 }}>层</th>
                <th>内容</th>
                <th style={{ width: 70 }}>置信</th>
                <th style={{ width: 100 }}>更新时间</th>
                <th style={{ width: 70 }}>状态</th>
                <th style={{ width: 60 }} />
              </tr>
            </thead>
            <tbody>
              {records.map((record) => {
                const meta = layerMeta(record.layer);
                return (
                  <tr key={record.id}>
                    <td className="mono" style={{ fontSize: 11 }}>
                      {record.id}
                    </td>
                    <td>
                      <Badge kind={meta.kind}>{meta.label}</Badge>
                    </td>
                    <td style={{ fontSize: 12 }}>{record.content}</td>
                    <td className="mono">{record.confidence.toFixed(2)}</td>
                    <td className="mono" style={{ fontSize: 10 }}>
                      {fmtTime(record.updated_at)}
                    </td>
                    <td>
                      {record.status === "active" ? (
                        <Badge kind="ok">有效</Badge>
                      ) : record.status === "superseded" ? (
                        <Badge kind="warn">已覆盖</Badge>
                      ) : (
                        <Badge kind="err">已删除</Badge>
                      )}
                    </td>
                    <td>
                      {record.status !== "deleted" && (
                        <button
                          className="ghost"
                          disabled={deleting === record.id}
                          onClick={() => void handleDelete(record)}
                        >
                          {deleting === record.id ? "…" : "删除"}
                        </button>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}
      </Card>

      <Card
        title="Token 用量"
        actions={
          <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
            <label className="hint">最近</label>
            <select value={days} onChange={(e) => setDays(Number(e.target.value))}>
              {[1, 7, 30].map((n) => (
                <option key={n} value={n}>
                  {n} 天
                </option>
              ))}
            </select>
          </div>
        }
      >
        {usageState.loading && !usage ? (
          <Loading text="读取用量" />
        ) : usageState.error ? (
          <ErrorBox message={usageState.error} />
        ) : !usage || usage.totals.turns === 0 ? (
          <Empty>最近 {days} 天没有用量记录。</Empty>
        ) : (
          <>
            <div className="grid grid-4">
              <Metric label="轮次" value={fmtNumber(usage.totals.turns)} />
              <Metric label="输入 token" value={fmtNumber(usage.totals.prompt_tokens)} />
              <Metric
                label="输出 token"
                value={fmtNumber(usage.totals.completion_tokens)}
              />
              <Metric
                label="估算费用"
                value={
                  usage.cost.total > 0
                    ? `${usage.cost.total.toFixed(4)} ${usage.cost.currency}`
                    : "未配置单价"
                }
                hint="LLM_PRICE_* 为 0 时只统计 token"
              />
            </div>

            <table style={{ marginTop: 12 }}>
              <thead>
                <tr>
                  <th style={{ width: 120 }}>日期</th>
                  <th style={{ width: 80 }}>轮次</th>
                  <th>输入 token</th>
                  <th>输出 token</th>
                  <th>合计</th>
                </tr>
              </thead>
              <tbody>
                {usage.days.map((day) => (
                  <tr key={day.day}>
                    <td className="mono" style={{ fontSize: 11 }}>
                      {day.day}
                    </td>
                    <td className="mono">{day.turns}</td>
                    <td className="mono">{fmtNumber(day.prompt_tokens)}</td>
                    <td className="mono">{fmtNumber(day.completion_tokens)}</td>
                    <td className="mono">{fmtNumber(day.total_tokens)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </>
        )}
      </Card>

      <Alert kind="info">
        记忆按 <span className="mono">device_id</span> 隔离，当前设备：
        <span className="mono"> {device || "（空）"}</span>。检索为 BM25 + TF-IDF 混合排序，
        每轮最多注入 3 条、300 字；超出 token 预算时先丢最旧历史。
      </Alert>
    </>
  );
}
