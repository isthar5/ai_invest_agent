import { publication } from "./publication";
import { useResearchJobs } from "./useResearchJobs";
import { useState, useEffect, useRef } from "react";
import Markdown from "react-markdown";
import gfm from "remark-gfm";
import * as chart from "echarts/core";
import { BarChart, LineChart } from "echarts/charts";
import {
  LegendComponent,
  TooltipComponent,
  GridComponent,
} from "echarts/components";
import { SVGRenderer } from "echarts/renderers";
import "./studio.css";
chart.use([
  BarChart,
  LineChart,
  LegendComponent,
  TooltipComponent,
  GridComponent,
  SVGRenderer,
]);
type Row = Record<string, any>;
const modes: Record<string, string> = {
  annual: "年度",
  single: "单季度",
  ytd: "年初累计",
  ttm: "滚动四季",
};
const names = [
  "营业收入",
  "合并净利润",
  "归母净利润",
  "毛利率",
  "净利率",
  "经营现金流",
  "短期借款",
  "长期借款",
  "资产负债率",
  "现金短债覆盖率",
  "购建长期资产支出",
  "在建工程",
  "营运资本",
  "自由现金流",
  "货币资金",
  "一年内到期非流动负债",
];
const groups: [string, number[]][] = [
  ["经营规模", [0]],
  ["盈利能力", [3, 4]],
  ["盈利质量", [5, 1, 2]],
  ["债务结构", [6, 7, 15]],
  ["资本开支与项目", [10, 11]],
  ["现金短债覆盖", [9]],
];
function plotValue(c?: Row) {
  return c
    ? Number(c.plot).toLocaleString("zh-CN", {
        minimumFractionDigits: 2,
        maximumFractionDigits: 2,
      })
    : "未知";
}
async function get(url: string) {
  const r = await fetch(url);
  const j = await r.json();
  if (!r.ok) throw Error(j.detail);
  return j;
}
function Trend({
  rows,
  ids,
  keys,
  open,
  mode,
}: {
  rows: Row[];
  ids: number[];
  keys: string[];
  open: (r: Row, c: Row) => void;
  mode: string;
}) {
  const el = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const ch = chart.init(el.current, null, { renderer: "svg" });
    ch.setOption({
      animation: false,
      color: ["#087b74", "#df9035", "#6682b0"],
      tooltip: { trigger: "axis", renderMode: "richText" },
      legend: { bottom: 0, icon: "circle", itemWidth: 9 },
      grid: { left: 5, right: 22, top: 15, bottom: 36, containLabel: true },
      xAxis: {
        type: "category",
        data: rows.map((r) =>
          mode === "annual" ? r.period.slice(0, 4) : r.period,
        ),
        axisLine: { show: false },
        axisTick: { show: false },
      },
      yAxis: { type: "value", splitLine: { lineStyle: { color: "#edf1f2" } } },
      series: ids.map((i) => ({
        name: names[i],
        type: [3, 4, 9].includes(i) ? "line" : "bar",
        symbolSize: 8,
        barMaxWidth: 49,
        itemStyle: { borderRadius: [3, 3, 0, 0] },
        data: rows.map((r) => r.current[keys[i]]?.plot ?? null),
      })),
    });
    ch.on("click", (p) => {
      const row = rows[p.dataIndex];
      if (row) open(row, row.current[keys[ids[p.seriesIndex!]]]);
    });
    const watcher = new ResizeObserver(() => ch.resize());
    watcher.observe(el.current!);
    return () => {
      watcher.disconnect();
      ch.dispose();
    };
  }, [rows, mode]);
  return <div ref={el} style={{ height: 205 }} />;
}
const entry = new URLSearchParams(location.search);
export default function Studio() {
  const [lib, setLib] = useState<Row>({}),
    [co, setCo] = useState(""),
    [filter, setFilter] = useState(""),
    [mode, setMode] = useState(entry.has("signal") ? "single" : "annual"),
    [data, setData] = useState<Row>(),
    [err, setErr] = useState("");
  useEffect(() => {
    get("/api/studio")
      .then((j) => {
        setLib(j);
        setCo(
          Object.keys(j).find((k) => k === entry.get("company")) ||
            Object.keys(j).sort()[0],
        );
        if (!Object.keys(j).length) setErr("暂无已配置企业");
      })
      .catch((e) => setErr(String(e)));
  }, []);
  useEffect(() => {
    if (!co) return;
    let live = true;
    setData(undefined);
    setErr("");
    get("/api/studio/" + co + "?mode=" + mode)
      .then((d) => {
        if (live) setData(d);
      })
      .catch((e) => {
        if (live) setErr(String(e));
      });
    return () => {
      live = false;
    };
  }, [co, mode]);
  return (
    <div className="studio">
      <header>
        <a href="/">◩　ChemInvest</a>
        <span>企业研究工作台</span>
        <a href="/industry">化工观察池</a>
        <a href="/reports">报告档案 ↗</a>
      </header>
      <div className="layout">
        <aside>
          <small>关注企业　/　{Object.keys(lib).length}</small>
          <input
            placeholder="搜索名称或证券代码"
            value={filter}
            onChange={(e) => setFilter(e.target.value)}
          />
          {Object.keys(lib)
            .sort()
            .filter((k) => (k + lib[k].ticker).includes(filter))
            .map((k) => (
              <button
                key={k}
                className={k === co ? "on" : ""}
                onClick={() => {
                  setData(undefined);
                  setCo(k);
                  if (k === co) setData(data);
                }}
              >
                {k} <small>{lib[k].ticker}</small>
              </button>
            ))}
          <p>
            本地财报库
            <br />
            原始报告只读 · 事后分析
          </p>
        </aside>
        {err ? (
          <p>{err}</p>
        ) : data && data.history.length ? (
          <Desk
            key={co + mode}
            {...{ co, mode, data }}
            change={(v: string) => {
              setData(undefined);
              setMode(v);
            }}
            company={lib[co]}
          />
        ) : (
          <p>{data ? "暂无可比期间" : "读取可信状态…"}</p>
        )}
      </div>
    </div>
  );
}
function Desk({
  co,
  company,
  data,
  mode,
  change,
}: {
  co: string;
  company: Row;
  data: Row;
  mode: string;
  change: (s: string) => void;
}) {
  const signal =
    entry.get("company") === co && mode === "single"
      ? entry.get("signal")
      : null;
  const [period, setPeriod] = useState<string>(
      data.history.find((r: Row) => signal && r.period === entry.get("period"))
        ?.period ?? data.history.at(-1).period,
    ),
    [tab, setTab] = useState(signal ? 3 : 0),
    [drawer, setDrawer] = useState<Row>(),
    [version, setVersion] = useState(Object.keys(company.reports).at(-1) || ""),
    [editing, setEditing] = useState(false),
    [notice, setNotice] = useState(""),
    [question, setQuestion] = useState(signal || ""),
    [blueprint, setBlueprint] = useState("earnings"),
    [project, setProject] = useState(""),
    [strategy, setStrategy] = useState("local"),
    [budget, setBudget] = useState("0.25");
  const { jobs, submit, busy, error, action } = useResearchJobs(co);
  const [legacy] = useState<Row[]>(() =>
    JSON.parse(localStorage.getItem("history/" + co) || "[]"),
  );
  const runs = [...jobs, ...legacy];
  const liveReport = jobs.find((r) => r.markdown && r.id === version);
  const original = liveReport?.markdown || company.reports[version] || "",
    id = "studio-v1/" + co + "/" + version + "/" + original.length;
  const [doc, setDoc] = useState(""),
    [status, setStatus] = useState("");
  const paid = strategy !== "local";
  const blocked =
    (strategy === "full" && mode !== "annual") ||
    (strategy === "deep" && period.endsWith("Q4"));
  const modesInfo: Record<string, string> = {
    local: "Local · 离线查询",
    quick: "Quick · 快速研究",
    deep: "Deep · 主动调查",
    full: "Full Report · 完整报告",
  };
  const modelStatus: Record<string, string> = {
    queued: "已排队",
    running: "执行中",
    failed: "失败",
    interrupted: "中断",
    completed: "已完成",
    cancelled: "已取消",
  };
  function research() {
    if (
      paid &&
      !window.confirm(
        "确认调用 DeepSeek Flash？将发送研究目标、公开财报片段与计算结果。任务上限 ¥" +
          budget +
          "，中途取消仍可能计费。",
      )
    )
      return;
    submit({
      company: co,
      period,
      goal: question.trim(),
      mode,
      strategy,
      blueprint: strategy === "full" ? blueprint : "generic",
      project: strategy === "full" && blueprint === "event" ? project : "",
      budget: paid ? Number(budget) : 0,
    });
  }
  useEffect(() => {
    const saved = JSON.parse(localStorage.getItem(id) || "null");
    setDoc(saved?.text ?? original);
    setStatus(
      saved?.status || (liveReport ? "DeepSeek 新生成 · 待复核" : version),
    );
    setNotice("");
    setEditing(false);
  }, [id]);

  const rows: Row[] = data.history.filter((r: Row) => r.period <= period),
    last = rows.at(-1)!,
    keys = data.keys;
  const base = "/api/studio/" + co + "/pdf/";
  const label = (s: string) => (mode === "annual" ? s.slice(0, 4) + "年" : s);
  function calc(row: Row, c?: Row) {
    if (c) setDrawer({ row, c });
  }
  async function source(
    file: string,
    page?: number,
    content = "",
    basis = "",
    metric = "",
    relation = "引用依据",
  ) {
    const idx = data.files.indexOf(file),
      url = base + idx;
    const info = {
      file,
      page,
      url: idx >= 0 ? url : "",
      content,
      basis,
      metric,
      relation,
    };
    setDrawer(info);
    if (idx >= 0 && page && !content) {
      try {
        const x = await get(url + "/" + page);
        setDrawer((prev) =>
          prev === info ? { ...info, content: x.text } : prev,
        );
      } catch {
        setDrawer((prev) => (prev === info ? { ...info, url: "" } : prev));
      }
    }
  }
  function tableCell(node: any, children: React.ReactNode) {
    const lines = doc.split("\n");
    const index = node.position.start.line - 1;
    const row = lines[index] || "";
    const col =
      body.split("\n")[index].slice(0, node.position.start.column).split("|")
        .length - 1;
    let top = index;
    while (top > 0 && lines[top - 1].startsWith("|")) top--;
    const title = lines[top].split("|")[col]?.trim();
    const year = original.match(/\d{4}/)?.[0];
    const annual = /^\d{4}$/.test(title);
    const slot = annual ? title + "Q4" : year + title;
    const metric = row.split("|")[1]?.trim();
    const aliases: Record<string, string> = {
      归母净利润: keys[2],
      经营现金流净额: keys[5],
      购建长期资产支付现金: keys[10],
    };
    const key = aliases[metric] || metric;
    const checkable =
      col > 1 &&
      (annual || /^Q[1-4]$/.test(title)) &&
      keys.includes(key) &&
      row.split("|")[col]?.includes("[");
    return (
      <td>
        {children}
        {checkable && (
          <button
            className="cite check"
            title="核对同期原表与计算"
            onClick={async () => {
              const m = annual ? "annual" : "single";
              try {
                const source =
                  m === mode
                    ? data
                    : await get("/api/studio/" + co + "?mode=" + m);
                const record = source.history.find(
                  (r: Row) => r.period === slot,
                );
                if (record?.current[key]) calc(record, record.current[key]);
                else setDrawer({ file: "该期间无可核验的计算记录" });
              } catch {
                setDrawer({ file: "无法读取计算记录" });
              }
            }}
          >
            ƒ
          </button>
        )}
      </td>
    );
  }
  function cite(ref: string) {
    if (ref.startsWith("T")) {
      document.getElementById(ref)?.scrollIntoView();
      return;
    }
    if (ref.startsWith("P")) {
      const a = (liveReport?.refs || data.refs)[ref],
        yr = a?.year || original.match(/\d{4}/)?.[0];
      source(
        data.files.find((s: string) => s.includes(yr + "年年度")) || "",
        Number(ref.slice(1).split(".")[0]),
        a?.content,
        yr + " 年报 · 实际期间见原文",
        ref,
      );
      return;
    }
    const line = original
        .split("\n")
        .find((l: string) => l.startsWith("- [" + ref + "] ")),
      m = line?.match(/\] (.+?\.pdf).*?第\s*(\d+)\s*页/);
    if (m) source(m[1], +m[2]);
    else setDrawer({ file: "缺少原始定位" });
  }
  function save(state: string) {
    try {
      localStorage.setItem(id, JSON.stringify({ text: doc, status: state }));
      setStatus(state);
      setNotice("已保存至此浏览器");
      setEditing(false);
    } catch {
      setNotice("保存失败，请导出备份");
    }
  }
  function download() {
    const blob = new Blob(
      [
        "> " +
          co +
          " · " +
          status +
          " · 事后分析\n\n" +
          doc +
          "\n\n## 财务附表 · " +
          modes[mode] +
          " · 合并口径\n\n|期间|指标|金额或比率|来源|\n|---|---|---|---|\n" +
          rows
            .flatMap((r) =>
              Object.values<Row>(r.current).map(
                (c) =>
                  "|" +
                  [
                    label(r.period),
                    c.metric,
                    c.value + c.unit,
                    c.operands
                      .map((o: Row) => o.source + " p." + (o.page_num || "?"))
                      .join("、"),
                  ].join("|") +
                  "|",
              ),
            )
            .join("\n"),
      ],
      { type: "text/markdown" },
    );
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = co + "-" + status + ".md";
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 5000);
  }
  const body = doc
    .replace(/\[(\d+(?:[,，、 ]+\d+)*)\](?!\()/g, (_, s) =>
      s
        .split(/[,，、 ]+/)
        .map((v: string) => "[" + v + "](#ref-" + v + ")")
        .join(""),
    )
    .replace(/P\d+\.\d+|T\d+/g, (v) => "[" + v + "](#ref-" + v + ")");
  const [projectFilter, setProjectFilter] = useState("");
  const projects = data.projects
    .filter((p: Row) => p.title.includes(projectFilter))
    .filter((p: Row) => Number(p.year) <= Number(period.slice(0, 4)));
  return (
    <main>
      <div className="head">
        <div>
          <small>{company.ticker}　/　企业研究</small>
          <h1>{co}</h1>
        </div>
        <select value={mode} onChange={(e) => change(e.target.value)}>
          {Object.entries(modes).map(([k, v]) => (
            <option key={k} value={k}>
              {v}
            </option>
          ))}
        </select>
        <select value={period} onChange={(e) => setPeriod(e.target.value)}>
          {data.history.map((r: Row) => (
            <option key={r.period} value={r.period}>
              {label(r.period)}
            </option>
          ))}
        </select>
        <button className="primary" onClick={() => setTab(3)}>
          ＋ 补充调查
        </button>
      </div>
      <nav>
        {["财务概览", "研究报告", "项目与假设", "调查记录"].map((n, i) => (
          <button
            key={n}
            className={tab === i ? "on" : ""}
            onClick={() => setTab(i)}
          >
            {n}
          </button>
        ))}
      </nav>
      <section className={tab ? "paperOnly" : ""}>
        <p>
          合并报表 · {modes[mode]} ·
          本期原表　/　金额为亿元，存量取期末。点击指标或图形查看公式与原件。
        </p>
        <div className="metrics">
          {[0, 1, 5, 8].map((i) => {
            const c = last.current[keys[i]],
              delta = last.cards.find(
                (v: Row) => v.metric === keys[i] + "同比增长率",
              );
            return (
              <button key={i} onClick={() => calc(last, c)}>
                {names[i]} <small>↗</small>
                <b>
                  {plotValue(c)}
                  <small>{i === 8 ? " %" : " 亿"}</small>
                </b>
                <small>
                  {delta
                    ? "同比 " + delta.value + "%"
                    : c
                      ? "原表及计算详情"
                      : "缺少可比数据"}
                </small>
              </button>
            );
          })}
        </div>
        <div className="charts">
          {groups.map(([title, ids]) => (
            <article key={title}>
              <h3>
                {title}
                <small>
                  {ids[0] === 3 ? "%" : ids[0] === 9 ? "倍" : "亿元"}
                </small>
              </h3>
              <Trend
                rows={rows}
                ids={ids}
                keys={keys}
                open={calc}
                mode={mode}
              />
            </article>
          ))}
        </div>
        <article>
          <h3>原表与计算明细 · {label(period)}</h3>
          {keys.map((k: string, i: number) => (
            <button
              className="line"
              key={k}
              onClick={() => calc(last, last.current[k])}
            >
              {names[i]}{" "}
              <strong>
                {last.current[k]?.value ?? "未知"} {last.current[k]?.unit}　↗
              </strong>
            </button>
          ))}
          <details>
            <summary>缺失与不可比事项</summary>
            {last.gaps.join("；")}
          </details>
        </article>
      </section>
      {tab === 1 && (
        <section>
          <div className="actions">
            <select
              value={version}
              onChange={(e) => setVersion(e.target.value)}
            >
              {jobs
                .filter((r) => r.markdown)
                .map((r) => (
                  <option key={r.id} value={r.id}>
                    {r.period.slice(0, 4)} · DeepSeek · {r.id.slice(0, 8)}
                  </option>
                ))}
              {Object.keys(company.reports).map((k) => (
                <option key={k}>{k}</option>
              ))}
            </select>
            <button
              onClick={() => {
                setDoc(original);
                setStatus(liveReport ? "DeepSeek 新生成 · 待复核" : version);
                setEditing(false);
                setNotice("只读原稿 · 已保存副本仍保留");
              }}
            >
              查看原稿
            </button>
            <button
              onClick={() => {
                const saved = JSON.parse(localStorage.getItem(id) || "null");
                if (saved) {
                  setDoc(saved.text);
                  setStatus(saved.status);
                  setEditing(false);
                  setNotice("已恢复本机保存版本");
                } else setNotice("本机尚无保存版本");
              }}
            >
              重开副本
            </button>
            <button onClick={() => setEditing(!editing)}>
              {editing ? "预览" : "编辑 Markdown"}
            </button>
            <button onClick={() => save("人工草稿")}>保存草稿</button>
            <button onClick={() => save("人工复核稿")}>确认复核</button>
            <button onClick={download}>导出 MD</button>
            {doc.includes("年报回顾") && (
              <button
                disabled={editing}
                onClick={() => {
                  const html = publication(
                    doc,
                    doc === original ? status : "人工修改 · " + status,
                  );
                  if (!html) {
                    setNotice("报告结构已改变，请使用普通打印");
                    return;
                  }
                  const url = URL.createObjectURL(
                    new Blob([html], { type: "text/html;charset=utf-8" }),
                  );
                  window.open(url, "_blank", "noopener,noreferrer");
                  setTimeout(() => URL.revokeObjectURL(url), 120000);
                }}
              >
                图文研报 / PDF
              </button>
            )}
            <button
              disabled={editing}
              title="预览后打印"
              onClick={() => window.print()}
            >
              打印 / PDF
            </button>
          </div>
          <p>
            历史报告 · 期间以正文为准，财务附表按顶部选择　/　{status}　{notice}
          </p>
          {editing ? (
            <textarea
              className="editor"
              value={doc}
              onChange={(e) => {
                setDoc(e.target.value);
                setStatus("未保存人工修改");
                setNotice("");
              }}
            />
          ) : (
            <div className="reader">
              <div>
                {doc
                  .split("\n")
                  .filter((l) => l.startsWith("## "))
                  .map((l, i) => (
                    <button
                      key={i}
                      onClick={() =>
                        document.getElementById("sec" + i)?.scrollIntoView()
                      }
                    >
                      {l.slice(3)}
                    </button>
                  ))}
              </div>
              <article className="markdown">
                {liveReport?.papers && (
                  <details key={liveReport.id}>
                    <summary>研究底稿 · 不随正文导出</summary>
                    <p>{liveReport.papers.blueprint.objective}</p>
                    <p>调查方向　{liveReport.papers.questions.join(" / ")}</p>
                    <p>
                      待验证假设　
                      {String(liveReport.papers.hypothesis || "暂无")}
                    </p>
                    <p>
                      证据限制　
                      {String(
                        liveReport.papers.gap ||
                          liveReport.papers.blueprint.limits,
                      )}
                    </p>
                    {liveReport.papers.calculations.map(
                      (v: string, i: number) => (
                        <p key={i}>{v}</p>
                      ),
                    )}
                    {liveReport.papers.history.map((r: Row, i: number) => (
                      <pre key={i} style={{ whiteSpace: "pre-wrap" }}>
                        {r.year} · {r.ref}
                        {"\n"}
                        {r.content}
                      </pre>
                    ))}
                    {Object.keys(liveReport.papers.evidence).map((key) => (
                      <p key={key}>
                        <button onClick={() => cite(key)}>
                          {liveReport.papers.used.includes(key)
                            ? "正文引用"
                            : "候选材料"}{" "}
                          · {key}
                        </button>{" "}
                        {liveReport.papers.evidence[key]}
                      </p>
                    ))}
                  </details>
                )}
                <Markdown
                  remarkPlugins={[gfm]}
                  components={{
                    img: () => null,
                    td: ({ node, children }) => tableCell(node, children),
                    h2: ({ node, children }) => (
                      <h2
                        id={
                          "sec" +
                          doc
                            .split("\n")
                            .slice(0, (node?.position?.start.line || 1) - 1)
                            .filter((l) => l.startsWith("## ")).length
                        }
                      >
                        {children}
                      </h2>
                    ),
                    a: ({ href, children, node }) => {
                      const ref = href?.split("#ref-")[1];
                      if (!ref) return <span>{children}</span>;
                      if (
                        ref.startsWith("T") &&
                        doc
                          .split("\n")
                          [(node?.position?.start.line || 1) - 1]?.startsWith(
                            "**T",
                          )
                      )
                        return <span id={ref}>{ref}</span>;
                      return (
                        <button className="cite" onClick={() => cite(ref)}>
                          {children}
                        </button>
                      );
                    },
                  }}
                >
                  {body || "暂无研究报告"}
                </Markdown>
              </article>
            </div>
          )}
        </section>
      )}
      {tab === 2 && (
        <>
          <article>
            <h3>历史经营假设 · 全部复核期间</h3>
            {!data.hypotheses.length && "暂无记录"}
            {data.hypotheses.map((h: Row, i: number) => (
              <details key={i}>
                <summary>
                  {h.year}Q{h.quarter}　{h.hypothesis}　{h.status} · 复核{" "}
                  {String(h.last_review || "未记录")}
                </summary>
                {["support", "counter"].map((k) => (
                  <div key={k}>
                    {k === "support" ? "支持证据" : "反证"}　
                    {h[k]?.flat().map((c: Row, j: number) => (
                      <button
                        className="cite"
                        key={j}
                        onClick={() => setDrawer({ c, row: { cards: [] } })}
                      >
                        {c.period} {c.metric} {c.value}
                        {c.unit}
                      </button>
                    ))}
                  </div>
                ))}
              </details>
            ))}
          </article>
          <article>
            <h3>项目披露时间线 · 年报原列</h3>
            <input
              placeholder="按项目名筛选历年观测"
              value={projectFilter}
              onChange={(e) => setProjectFilter(e.target.value)}
            />
            <p>按观测年度排列。原列缺表头或单位时仅供定位，转固不代表投产。</p>
            {!projects.length && "无可定位项目"}
            {projects.map((p: Row, i: number) => (
              <details key={i}>
                <summary>
                  {p.year}　{p.title}
                </summary>
                <pre>{p.content}</pre>
                <small>
                  {p.date} · {p.ref} · PDF 页码未知
                </small>
              </details>
            ))}
          </article>
        </>
      )}
      {tab === 3 && (
        <>
          <article>
            <h3>
              补充调查 · {label(period)} {modes[mode]}
            </h3>
            <div className="actions">
              <select
                aria-label="研究模式"
                value={strategy}
                onChange={(e) => setStrategy(e.target.value)}
              >
                {Object.entries(modesInfo).map(([k, v]) => (
                  <option key={k} value={k}>
                    {v}
                  </option>
                ))}
              </select>
              {strategy === "full" && (
                <>
                  <select
                    aria-label="研报类型"
                    value={blueprint}
                    onChange={(e) => setBlueprint(e.target.value)}
                  >
                    <option value="earnings">财报点评</option>
                    <option value="event">重大事件点评</option>
                    <option value="generic">经营与信用研究（通用）</option>
                  </select>
                  {blueprint === "event" && (
                    <select
                      aria-label="研究项目"
                      value={project}
                      onChange={(e) => setProject(e.target.value)}
                    >
                      <option value="">选择历年在建项目</option>
                      {Array.from(
                        new Set<string>(
                          data.projects
                            .filter(
                              (r: Row) => r.year <= Number(period.slice(0, 4)),
                            )
                            .map((r: Row) => r.title),
                        ),
                      ).map((name) => (
                        <option key={name}>{name}</option>
                      ))}
                    </select>
                  )}
                </>
              )}
              {paid && (
                <label>
                  单任务上限 ¥{" "}
                  <input
                    aria-label="费用上限"
                    style={{ width: 94 }}
                    type="number"
                    value={budget}
                    min="0.01"
                    max="1"
                    step="0.01"
                    onChange={(e) => setBudget(e.target.value)}
                  />
                </label>
              )}
            </div>
            <p>
              {!paid
                ? "仅本地财务工具 · 无模型费用"
                : strategy === "quick"
                  ? "DeepSeek Flash · 1 轮解读 / 1 次财务调查"
                  : "DeepSeek Flash · 最多 2 轮模型调用 / 3 次工具调查 · 支持与反证"}
              　
              {blocked
                ? strategy === "full"
                  ? "请选择年度"
                  : "请选择第一至第三季度，年度请用完整报告"
                : "任务在后台运行，刷新后可查看。"}
            </p>
            <p>
              只输入公开研究问题，请勿输入密钥或内部资料。首次调用前预留费用，最终金额以服务商账单为准。
            </p>
            <textarea
              placeholder="例如：营业收入与净利润同比变化如何？"
              maxLength={600}
              value={question}
              onChange={(e) => setQuestion(e.target.value)}
            />
            <button
              className="primary"
              disabled={
                !question.trim() ||
                busy ||
                blocked ||
                (paid && !(+budget > 0 && +budget <= 1))
              }
              onClick={research}
            >
              开始调查
            </button>{" "}
            {error && <p role="alert">{error}</p>}
          </article>
          <h2>研究任务 · {runs.length}</h2>
          {runs.map((run, i) => (
            <article key={run.id || i}>
              <h3>{run.goal || run.question}</h3>
              <small>
                {run.period} · {modes[run.mode]} ·{" "}
                {modesInfo[run.strategy] || "历史离线记录"} ·{" "}
                {modelStatus[run.status] || run.status}　{run.id?.slice(0, 8)}
              </small>
              <p aria-live="polite">
                {run.stage}　{run.warning}
              </p>
              {run.id && (
                <>
                  <div className="actions">
                    <span>
                      工具 {run.calls.length}/{run.max_tools}
                    </span>
                    <span>
                      模型 {run.model_calls}/{run.max_models}
                    </span>
                    <span>
                      输入 / 输出 {run.input_tokens} / {run.output_tokens}{" "}
                      tokens
                    </span>
                    <span>
                      {run.waiting ? "含预留" : "估算"} ¥
                      {(run.micro / 1000000).toFixed(5)} / ¥
                      {run.budget_micro / 1000000}
                    </span>
                  </div>
                  {["running", "queued"].includes(run.status) && (
                    <button
                      disabled={run.cancel}
                      onClick={() => action(run.id, "cancel")}
                    >
                      {run.cancel ? "等待停止" : "取消任务"}
                    </button>
                  )}
                  {["failed", "interrupted", "cancelled"].includes(
                    run.status,
                  ) &&
                    !run.waiting && (
                      <button
                        onClick={() => {
                          if (
                            run.strategy === "local" ||
                            confirm(
                              "沿用原剩余预算恢复，可能继续付费，是否确认？",
                            )
                          )
                            action(run.id, "resume");
                        }}
                      >
                        恢复检查点
                      </button>
                    )}
                  {run.markdown && (
                    <button
                      className="primary"
                      onClick={() => {
                        setVersion(run.id);
                        setEditing(false);
                        setTab(1);
                      }}
                    >
                      打开生成报告
                    </button>
                  )}
                  {run.strategy === "full" && run.markdown && (
                    <p>
                      自动生成草稿 ·
                      引用可定位不代表经营归因已核实，请在发布前复核。
                    </p>
                  )}
                  {run.plan && (
                    <p>
                      支持方向　{run.plan.support}
                      <br />
                      反证方向　{run.plan.counter}　{run.plan.credit}
                    </p>
                  )}
                  {run.calls.map((c: Row, k: number) => (
                    <div key={k}>
                      ✓{" "}
                      {(
                        { support: "支持线索", counter: "反证线索" } as Record<
                          string,
                          string
                        >
                      )[c.tool] || c.tool}
                      　{c.topic} · {c.refs?.length || 0} 条证据
                    </div>
                  ))}
                  {run.claims?.map((c: Row, k: number) => (
                    <p key={k}>
                      <b>{c.kind || "模型分析"}</b>　{c.text}　
                      {c.refs?.map((ref: string) => {
                        const cards = Object.values<Row[]>(
                          run.result.bound_evidence,
                        ).flat();
                        const x = cards.find((o) => o.evidence_id === ref);
                        return x ? (
                          <button
                            key={ref}
                            className="cite"
                            onClick={() =>
                              x.content
                                ? source(
                                    x.source,
                                    x.page_num,
                                    x.content,
                                    x.actual_period,
                                    x.metric,
                                    "研究线索",
                                  )
                                : setDrawer({ c: x, row: { cards } })
                            }
                          >
                            {x.metric} ↗
                          </button>
                        ) : null;
                      })}
                    </p>
                  ))}
                </>
              )}
              {run.result?.verified_findings.map((f: Row, j: number) => (
                <p key={j}>
                  {f.kind}　{f.text}
                </p>
              ))}
              {Object.values<Row[]>(run.result?.bound_evidence || {})
                .flat()
                .map((c, j) =>
                  c.content ? (
                    <button
                      key={j}
                      className="line"
                      onClick={() =>
                        source(
                          c.source,
                          c.page_num,
                          c.content,
                          c.actual_period,
                          c.metric,
                          "经营线索",
                        )
                      }
                    >
                      {c.section} · 原文 ↗
                    </button>
                  ) : (
                    <button
                      key={j}
                      className="cite"
                      onClick={() =>
                        setDrawer({
                          c,
                          row: {
                            cards: Object.values(
                              run.result.bound_evidence,
                            ).flat(),
                          },
                        })
                      }
                    >
                      {c.metric} {c.value}
                      {c.unit}
                    </button>
                  ),
                )}
              <p>{run.result?.pending?.join("；")}</p>
              <details>
                <summary>工具执行详情</summary>
                <pre>{JSON.stringify(run.calls, null, 2)}</pre>
              </details>
              {run.result?.verified_findings.length > 0 && (
                <button
                  onClick={() => {
                    setDoc(
                      doc +
                        "\n\n## 补充调查 · " +
                        run.period +
                        " " +
                        modes[run.mode] +
                        "\n\n" +
                        run.result.verified_findings
                          .map(
                            (f: Row) =>
                              f.text + " （" + f.refs.join("、") + "）",
                          )
                          .join("\n\n"),
                    );
                    setStatus("待复核人工草稿");
                    setEditing(true);
                    setTab(1);
                  }}
                >
                  将候选结果追加到草稿
                </button>
              )}
            </article>
          ))}
        </>
      )}
      {drawer && (
        <div className="veil" onClick={() => setDrawer(undefined)}>
          <div className="panel" onClick={(e) => e.stopPropagation()}>
            <button
              style={{ float: "right" }}
              onClick={() => setDrawer(undefined)}
            >
              关闭 ×
            </button>
            <small>{co}　/　证据工作区</small>
            {drawer.c ? (
              <>
                <h2>{drawer.c.metric}</h2>
                <p>
                  {drawer.c.basis === "annual"
                    ? drawer.c.period.slice(0, 4) + "年"
                    : drawer.c.period}{" "}
                  · 合并口径 · {modes[drawer.c.basis] || drawer.c.basis} ·
                  本期原表
                </p>
                <h1>
                  {drawer.c.value} {drawer.c.unit}
                </h1>
                <p>{drawer.c.formula}</p>
                {drawer.row.cards
                  .filter(
                    (a: Row) =>
                      drawer.c.inputs?.includes(a.evidence_id) ||
                      a.inputs?.[0] === drawer.c.evidence_id,
                  )
                  .map((a: Row) => (
                    <button
                      key={a.evidence_id}
                      className="line"
                      onClick={() => calc(drawer.row, a)}
                    >
                      {a.basis === "annual"
                        ? a.period.slice(0, 4) + "年"
                        : a.period}{" "}
                      {a.metric}　{a.value}
                      {a.unit} ↗
                    </button>
                  ))}
                <h3>原始操作数</h3>
                {drawer.c.operands?.map((o: Row, i: number) => (
                  <button
                    key={i}
                    className="line"
                    onClick={() =>
                      source(
                        o.source,
                        o.page_num,
                        "",
                        o.period + " " + o.basis + " · 合并",
                        o.metric,
                      )
                    }
                  >
                    {o.period} · {o.basis} · {o.metric}
                    <br />
                    {o.value} {o.unit}　/　原件 {o.page_num || "页码未知"} ↗
                  </button>
                ))}
                <p>仅按列示公式核算。涉及货币资金时，未扣受限部分。</p>
              </>
            ) : (
              <>
                <h2>{drawer.file}</h2>
                <p>
                  {drawer.relation} · {drawer.metric}{" "}
                  {drawer.basis || "实际期间及口径见原表"} ·{" "}
                  {drawer.page ? "PDF 第 " + drawer.page + " 页" : "缺少页码"}
                </p>
                {drawer.url ? (
                  <a
                    className="primary"
                    href={drawer.url + "#page=" + (drawer.page || "")}
                    target="_blank"
                    rel="noreferrer"
                  >
                    打开原始 PDF ↗
                  </a>
                ) : (
                  <p>原件未挂载或定位不可用</p>
                )}
                <pre>{drawer.content || "暂无原文片段"}</pre>
              </>
            )}
          </div>
        </div>
      )}
    </main>
  );
}
