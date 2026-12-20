import { useEffect, useState } from "react";

type Clue = {
  direction?: string;
  id: string;
  run: string;
  text: string;
  section?: string;
  page?: number;
};
type View = {
  status: string;
  support: Clue[];
  counter: Clue[];
  pending: Clue[];
};
type Amount = {
  metric: string;
  period: string;
  yuan: string;
  disclosure_version?: string;
  page_num?: number;
};
type MemoryData = {
  year: number;
  baseline?: string;
  quality: string;
  previous_quality?: string;
  options: { run: string; year: number; goal: string }[];
  review?: { run?: string; hypothesis?: string; topic?: string };
  differences: { previous: Amount; current: Amount }[];
  views: {
    topic: string;
    hypothesis: string;
    previous?: View;
    current: View;
    change: string;
  }[];
};

function Clues({ view, year }: { view?: View; year?: number }) {
  if (!view) return <p>无历史记录</p>;
  return (
    <div className="min-w-0">
      <strong>
        {year} · {view.status}
      </strong>
      {(["support", "counter", "pending"] as const).map((side) => (
        <div key={side}>
          <span className="text-slate-500">
            {side === "support"
              ? "支持"
              : side === "counter"
                ? "反证"
                : "口径待核"}{" "}
            {view[side].length}
          </span>
          {view[side].map((c) => (
            <details key={c.id} className="break-words">
              <summary className="cursor-pointer text-blue-700">
                {c.direction &&
                  (c.direction === "support" ? "待核支持 · " : "待核反证 · ")}
                {c.section || "年报"} · 页 {c.page || "缺失"}
              </summary>
              <p>{c.text}</p>
              <small className="break-all">
                {c.run} / {c.id}
              </small>
            </details>
          ))}
        </div>
      ))}
    </div>
  );
}

export default function Memory({
  run,
  session,
}: {
  run: string;
  session: string;
}) {
  const [open, toggle] = useState(false);
  const [baseline, choose] = useState("");
  const [data, set] = useState<MemoryData>();
  const [error, fail] = useState(false);
  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    set(undefined);
    fail(false);
    fetch(
      "/api/workflow/research/" +
        encodeURIComponent(run) +
        "/memory" +
        (baseline ? "?baseline=" + encodeURIComponent(baseline) : ""),
      {
        headers: { "X-Session-Id": session },
        signal: controller.signal,
        cache: "no-store",
      },
    )
      .then((r) => {
        if (!r.ok) throw Error();
        return r.json();
      })
      .then((d) => {
        if (!controller.signal.aborted) set(d);
      })
      .catch(() => {
        if (!controller.signal.aborted) fail(true);
      });
    return () => controller.abort();
  }, [open, baseline, run, session]);
  const year = data?.options.find((o) => o.run === data.baseline)?.year;
  return (
    <details
      onToggle={(e) => toggle(e.currentTarget.open)}
      className="mb-5 rounded-lg border border-blue-100 bg-blue-50/40 p-4 text-sm leading-6"
    >
      <summary className="cursor-pointer font-semibold text-blue-900">
        持续研究 · 历史观点与反证
      </summary>
      {error ? (
        <p>读取失败，请核对历史任务权限和证据记录。</p>
      ) : !data ? (
        <p>正在读取研究记录…</p>
      ) : (
        <>
          <p className="my-2 text-slate-600">
            按年报方向性表述匹配，口径待核的段落不参与判断，仅供核查。缺少线索不能推翻历史判断。原文金额已遮蔽。
          </p>
          {data.options.length ? (
            <select
              className="max-w-full rounded border p-2"
              aria-label="选择历史报告"
              value={data.baseline || ""}
              onChange={(e) => {
                set(undefined);
                choose(e.target.value);
              }}
            >
              <option value="">选择历史报告</option>
              {data.options.map((o) => (
                <option key={o.run} value={o.run}>
                  {o.year} · {o.goal} · {o.run.slice(0, 10)}
                </option>
              ))}
            </select>
          ) : (
            <p>
              当前研究库没有同会话、同企业、同口径的往年报告。本期作为起点。
            </p>
          )}
          {data.options.length > 0 && !data.baseline && (
            <p>最近年度存在多个版本，请选择基线。</p>
          )}
          {[data.quality, data.previous_quality].includes("blocked") && (
            <p>未通过发布检查的报告已排除。</p>
          )}
          {[data.quality, data.previous_quality].includes("review") && (
            <p className="text-amber-800">包含待复核报告，需核对披露口径。</p>
          )}
          {data.review?.topic && (
            <p>
              原任务安排复查　{data.review.hypothesis} · {data.review.topic} ·
              来源 {data.review.run?.slice(0, 10)}
            </p>
          )}
          {data.differences.map(({ previous: a, current: b }) => (
            <p key={a.metric + a.period} className="my-2 text-amber-900">
              同期披露差异 · {a.period} {a.metric}　{a.yuan} 元（
              {a.disclosure_version}，页 {a.page_num || "缺失"}）→ {b.yuan} 元（
              {b.disclosure_version}，页 {b.page_num || "缺失"}
              ），需核实调整原因。
            </p>
          ))}
          {data.views.map((v) => (
            <div key={v.topic + v.hypothesis} className="mt-3 border-t pt-3">
              <strong>
                {v.topic} · {v.hypothesis}
              </strong>
              　{v.change}
              <div className="mt-2 grid grid-cols-2 gap-4">
                <Clues view={v.previous} year={year} />
                <Clues view={v.current} year={data.year} />
              </div>
            </div>
          ))}
        </>
      )}
    </details>
  );
}
