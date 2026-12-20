import { useState } from "react";

import Memory from "./Memory";

type Card = {
  content: string;
  kind: string;
  company: string;
  report_year: number;
  scope: string;
  page_num?: string;
  formula?: string;
  inputs?: string[];
  section?: string;
};
type Fact = {
  metric: string;
  period: string;
  yuan: string;
  scope: string;
  disclosure_version: string;
  page_num?: number;
  section?: string;
  source?: string;
};
type Chapter = {
  title: string;
  body: string;
  refs: string[];
  diffs: { spans: string[][]; refs: string[]; kind?: string }[];
};
type Report = {
  header: string;
  cards: Record<string, Card>;
  inputs: Record<string, Fact>;
  chapters: Chapter[];
  quality: {
    status: "blocked" | "pass" | "review";
    checked: number;
    warnings: string[];
    errors: string[];
  };
};

export default function Workspace() {
  const [task, setTask] = useState({ run: "", session: "" });
  const [report, setReport] = useState<Report>();
  const [selected, select] = useState("");
  const [version, compare] = useState(-1);
  const [message, notify] = useState("");
  const [busy, wait] = useState(false);
  const card = report?.cards[selected];
  const q = report?.quality;
  function link(id: string) {
    return report && Object.hasOwn(report.cards, id) ? (
      <button
        className="rounded bg-blue-50 px-1.5 font-medium text-blue-800 hover:underline"
        onClick={() => {
          select(id);
          document
            .getElementById("source")
            ?.scrollIntoView({ block: "nearest" });
        }}
      >
        {id}
      </button>
    ) : (
      id
    );
  }
  function render(body: string) {
    return body.split("\n").map((line, i) => {
      if (line.startsWith("|---")) return null;
      if (line.startsWith("| "))
        return (
          <div
            key={i}
            className="grid grid-cols-[64px_48px_1fr_70px] gap-2 border-b py-2 text-sm"
          >
            {line
              .slice(1, -1)
              .split("|")
              .map((s, j) => (
                <span key={j}>{j ? s : link(s.trim())}</span>
              ))}
          </div>
        );
      const cite = line.startsWith("*依据") || line.startsWith("**S");
      return (
        <p
          key={i}
          className={cite ? "my-2 text-sm text-slate-600" : "leading-8"}
        >
          {line
            .replace(/\*/g, "")
            .split(/(S\d+\.\d+)/)
            .map((s, j) => (
              <span key={j}>{cite ? link(s) : s}</span>
            ))}
        </p>
      );
    });
  }
  return (
    <main className="h-screen overflow-auto bg-slate-50 text-slate-800">
      <form
        className="flex flex-wrap items-center gap-3 border-b bg-white p-4"
        onSubmit={async (e) => {
          e.preventDefault();
          const data = new FormData(e.currentTarget);
          select("");
          setReport(undefined);
          notify("");
          compare(-1);
          wait(true);
          try {
            const response = await fetch(
              "/api/workflow/research/" +
                encodeURIComponent(String(data.get("run")).trim()) +
                "/report",
              {
                headers: { "X-Session-Id": String(data.get("session")).trim() },
                cache: "no-store",
              },
            );
            if (!response.ok) throw Error();
            setTask({
              run: String(data.get("run")).trim(),
              session: String(data.get("session")).trim(),
            });
            setReport(await response.json());
          } catch {
            notify(
              "读取失败，请确认服务、研究库、会话和任务编号，并检查报告是否已生成。",
            );
          } finally {
            wait(false);
          }
        }}
      >
        <a href="/" className="text-blue-700">
          ← 工作台
        </a>
        <strong>研究报告</strong>
        <input
          className="rounded border p-2"
          name="session"
          aria-label="会话"
          defaultValue="annual"
          required
        />
        <input
          className="w-80 rounded border p-2"
          name="run"
          aria-label="研究任务编号"
          placeholder="研究任务编号 Run ID"
          required
        />
        <button
          disabled={busy}
          className="rounded bg-blue-700 px-4 py-2 text-white"
        >
          {busy ? "复核中…" : "打开报告"}
        </button>
      </form>
      {!report && (
        <p className="p-10 text-center">
          {message ||
            "输入同一研究库中已生成报告的会话和任务编号，查看证据及修订记录。"}
        </p>
      )}
      {report && q && (
        <div className="mx-auto grid max-w-7xl gap-5 p-5 lg:grid-cols-[1fr_350px]">
          <article className="min-w-0 rounded-xl border bg-white p-6">
            <h1 className="text-xl font-bold">
              {report.header.split("\n")[0].slice(2)}
            </h1>
            <div className="my-4 whitespace-pre-line text-sm text-slate-600">
              {report.header.split("\n").slice(1).join("\n").replace(/\*/g, "")}
            </div>
            <Memory {...task} />
            <select
              value={version}
              onChange={(e) => compare(Number(e.target.value))}
              className="rounded border p-2"
            >
              <option value={-1}>定稿</option>
              {report.chapters[0].diffs.map((_, i) => (
                <option key={i} value={i}>
                  {i ? "历史版 " + i : "初稿"} → 定稿
                </option>
              ))}
            </select>
            {report.chapters.map((ch, i) => {
              const d = ch.diffs[version];
              return (
                <section key={i} className="mt-6 border-t pt-5">
                  <h2 className="mb-3 font-semibold">
                    {i + 1}　{ch.title}
                  </h2>
                  {d && (
                    <div className="mb-4 rounded bg-slate-50 p-4 leading-7">
                      <p className="text-sm text-slate-500">
                        分析修订 · 红删绿增 · 原分类 {d.kind || "缺失"}
                      </p>
                      {d.spans.map(([op, a, b], j) =>
                        op === "equal" ? (
                          <span key={j}>{a}</span>
                        ) : (
                          <span key={j}>
                            <del className="bg-red-100">{a}</del>
                            <ins className="bg-green-100">{b}</ins>
                          </span>
                        ),
                      )}
                      <p className="text-sm">
                        引用 {d.refs.join("、") || "无"} →{" "}
                        {ch.refs.join("、") || "无"}
                      </p>
                    </div>
                  )}
                  {render(ch.body)}
                </section>
              );
            })}
          </article>
          <aside
            id="source"
            className="h-fit space-y-4 lg:sticky lg:top-4 lg:max-h-[94vh] lg:overflow-auto"
          >
            <div className="rounded-xl border bg-white p-5">
              <strong
                className={
                  q.status === "pass" ? "text-green-700" : "text-red-700"
                }
              >
                {
                  { pass: "通过检查", review: "待复核", blocked: "禁止发布" }[
                    q.status
                  ]
                }
              </strong>
              <p className="my-2 text-sm">
                已对照 {q.checked} 行财务底稿 · 未独立核实经营归因
              </p>
              {[...q.errors, ...q.warnings].map((s, i) => (
                <p key={i} className="text-sm text-amber-800">
                  {s}
                </p>
              ))}
            </div>
            <div className="break-words rounded-xl border bg-white p-5 text-sm leading-6">
              <strong>证据详情　{selected}</strong>
              {card ? (
                <>
                  <p>
                    {card.company} · {card.report_year} 年报 · {card.scope}
                  </p>
                  <p>
                    {card.kind} · {card.section} · PDF 页{" "}
                    {card.page_num || "缺失"}
                  </p>
                  <p className="my-3 whitespace-pre-wrap">{card.content}</p>
                  {card.formula && <p>公式　{card.formula}</p>}
                  {card.kind === "报表" && card.inputs?.length === 2 && (
                    <p>变动 = 本期 − 上期；正基数同比 = 变动 ÷ 上期 × 100%</p>
                  )}
                  {card.inputs?.map((id) => {
                    const f = report.inputs[id];
                    return (
                      <div key={id} className="mt-3 border-t pt-3">
                        {f ? (
                          <>
                            <strong>
                              {f.metric} · {f.period}
                            </strong>
                            <p className="tabular-nums">{f.yuan} 元</p>
                            <p>
                              {f.scope} · {f.disclosure_version || "版本未标明"}
                            </p>
                            <p>
                              {f.source} {f.section} · PDF 页{" "}
                              {f.page_num || "缺失"}
                            </p>
                          </>
                        ) : (
                          "输入未核实"
                        )}
                      </div>
                    );
                  })}
                </>
              ) : (
                <p>点击报告引用或表格索引查看原文、计算公式与输入。</p>
              )}
            </div>
          </aside>
        </div>
      )}
    </main>
  );
}
