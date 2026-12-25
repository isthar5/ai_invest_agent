import { useEffect, useState } from "react";
import "./studio.css";
import "./industry.css";
type Row = Record<string, any>;
const metric = [
  "营业收入",
  "净利润",
  "净利率",
  "经营活动产生的现金流量净额",
  "购建固定资产、无形资产和其他长期资产支付的现金",
  "资产负债率",
];
const modes: Record<string, string> = {
  ytd: "年初累计",
  single: "单季",
  annual: "全年",
  ttm: "TTM",
};
async function load(url: string) {
  const r = await fetch("/api/industry" + url);
  if (!r.ok)
    throw Error(
      r.headers.get("content-type")?.includes("json")
        ? (await r.json()).detail
        : "数据源不可用",
    );
  return r.json();
}
function yuan(v: any) {
  return v == null
    ? "—"
    : Number(v).toLocaleString("zh-CN", { maximumFractionDigits: 2 });
}
function range(p: string[]) {
  return p.length ? p[0] + " – " + p.at(-1) + " · " + p.length + "期" : "暂无";
}
function csv(rows: Row[]) {
  const cell = (v: any) => '"' + String(v ?? "").replaceAll('"', '""') + '"';
  const lines = [
    [
      "企业",
      "代码",
      "细分",
      "研究池",
      "能力",
      "可比候选",
      "利润表",
      "资产负债表",
      "现金流量表",
      "本地核验",
      "PDF",
      "MinerU",
      "Qdrant文本期间",
      "行情日",
      "收盘元",
      "总市值元",
      "估值日",
      "PE-TTM",
      "PB",
      "PIT因子期数",
      "项目原表数",
      "研报",
      "缺口",
    ],
    ...rows.map((r) => [
      r.name,
      r.tic,
      r.route,
      r.pool,
      r.level,
      r.peers,
      r.tables.income,
      r.tables.balance,
      r.tables.cashflow,
      r.local,
      r.pdf,
      r.miner,
      r.indexed ?? "连接未核实",
      r.date,
      r.close,
      r.totalmv,
      r.trade_date,
      r.pe_ttm,
      r.pb,
      r.factors,
      r.projects,
      r.reports,
      r.gaps,
    ]),
  ];
  const a = document.createElement("a");
  a.download = "化工覆盖矩阵.csv";
  a.href = URL.createObjectURL(
    new Blob(
      ["\ufeff" + lines.map((l) => l.map(cell).join(",")).join("\r\n")],
      { type: "text/csv" },
    ),
  );
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 3000);
}
export default function Industry() {
  const [all, setAll] = useState<Row[]>([]),
    [pool, setPool] = useState("全部"),
    [search, setSearch] = useState(""),
    [selected, setSelected] = useState<Row>(),
    [err, setErr] = useState(""),
    [view, setView] = useState("覆盖矩阵"),
    [year, setYear] = useState("");
  function fetchRows(refresh: boolean) {
    setErr("");
    setAll([]);
    load(refresh ? "?refresh=true" : "")
      .then((r: Row[]) => {
        setAll(
          r.sort(
            (a, b) =>
              b.local.length - a.local.length ||
              b.joint.length - a.joint.length,
          ),
        );
        setYear(
          [...new Set(r.flatMap((a) => Object.keys(a.comparison)))]
            .sort()
            .at(-1) || "",
        );
      })
      .catch((e) => setErr(String(e)));
  }
  useEffect(() => fetchRows(false), []);
  const rows = all.filter(
    (r) =>
      (pool === "全部" || pool === r.pool) &&
      (r.name + r.tic + r.segment + r.route).includes(search),
  );
  return (
    <div className="studio industry">
      <header>
        <a href="/studio">◩　ChemInvest</a>
        <span>化工研究　/　数据覆盖</span>
        <a href="/studio">企业工作台 ↗</a>
      </header>
      <main>
        <div className="head">
          <div>
            <small>研究范围　/　按 TDX 细分业务与相邻原料路线纳入</small>
            <h1>化工行业观察池</h1>
          </div>
          <button onClick={() => fetchRows(true)}>刷新本地资产</button>
          <button
            disabled={!rows.length}
            className="primary"
            onClick={() => csv(rows)}
          >
            导出覆盖矩阵
          </button>
        </div>
        <div className="metrics">
          {["全部", "核心", "重点", "观察"].map((p, i) => (
            <button
              key={p}
              className={pool === p ? "on" : ""}
              onClick={() => setPool(p)}
            >
              {p}企业
              <b>
                {all.length
                  ? all.filter((r) => !i || p === r.pool).length
                  : "…"}
              </b>
              <small>
                {
                  [
                    "仅纳入目标化工路线",
                    "本地季度核验",
                    "补充结构化财务",
                    "行情及资料缺口",
                  ][i]
                }
              </small>
            </button>
          ))}
        </div>
        <nav>
          {["覆盖矩阵", "年度财务比较", "行情与估值"].map((v) => (
            <button
              className={v === view ? "on" : ""}
              key={v}
              onClick={() => setView(v)}
            >
              {v}
            </button>
          ))}
          {view === "年度财务比较" && (
            <select value={year} onChange={(e) => setYear(e.target.value)}>
              {[...new Set(all.flatMap((a) => Object.keys(a.comparison)))]
                .sort()
                .reverse()
                .map((y) => (
                  <option key={y}>{y}</option>
                ))}
            </select>
          )}
          <input
            placeholder="企业、代码或细分业务"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
        </nav>
        <p>
          {err ||
            (!all.length
              ? "正在核对本地财报、行情和经营索引…"
              : rows.length +
                " 家 · 点击企业查看来源与缺口。同行仅为同细分且存在共同报表期的候选，仍须核实产品、原料路线与合并范围。")}
        </p>
        <article>
          <table>
            <thead>
              <tr>
                {[
                  "企业",
                  "业务分类",
                  ...(view === "覆盖矩阵"
                    ? [
                        "研究能力",
                        "三表齐备期数",
                        "PDF / MinerU",
                        "索引期数",
                        "PIT 期数",
                        "调查线索",
                      ]
                    : view === "年度财务比较"
                      ? [
                          "口径 · 元",
                          "收入",
                          "合并净利润",
                          "净利率 %",
                          "经营现金流",
                          "购建支出",
                          "负债率 %",
                        ]
                      : [
                          "行情日",
                          "收盘价 · 元",
                          "总市值 · 元",
                          "估值快照日",
                          "PE-TTM",
                          "PB",
                        ]),
                ].map((s) => (
                  <th key={s}>{s}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.tic} onClick={() => setSelected(r)}>
                  <td>
                    <button>{r.name}</button>
                    <br />
                    <small>{r.tic}</small>
                  </td>
                  <td>{r.route}</td>
                  {view === "覆盖矩阵" ? (
                    <>
                      <td>
                        <span className={r.pool === "观察" ? "" : "badge"}>
                          {r.level}
                        </span>
                        {!!r.peers.length && <small> · 同行候选</small>}
                      </td>
                      <td>{r.joint.length}</td>
                      <td>
                        {r.pdf.length} / {r.miner.length}
                      </td>
                      <td>{r.indexed?.length ?? "未核实"}</td>
                      <td>{r.factors}</td>
                      <td>{r.signal?.metric || "—"}</td>
                    </>
                  ) : view === "年度财务比较" ? (
                    <>
                      <td>{r.comparison[year]?.source || "暂无"}</td>
                      {metric.map((k) => (
                        <td key={k}>{yuan(r.comparison[year]?.values[k])}</td>
                      ))}
                    </>
                  ) : (
                    <>
                      <td>{r.date}</td>
                      <td>{yuan(r.close)}</td>
                      <td>{yuan(r.totalmv)}</td>
                      <td>{r.trade_date || "—"}</td>
                      <td>{yuan(r.pe_ttm)}</td>
                      <td>{yuan(r.pb)}</td>
                    </>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        </article>
      </main>
      {selected && <Detail r={selected} close={() => setSelected(undefined)} />}
    </div>
  );
}
function Detail({ r, close }: { r: Row; close: () => void }) {
  const [mode, setMode] = useState("ytd"),
    [period, setPeriod] = useState(""),
    [data, setData] = useState<Row>(),
    [cut, setCut] = useState(""),
    [factor, setFactor] = useState<Row | null>(),
    [err, setErr] = useState("");
  useEffect(() => {
    let live = true;
    setData(undefined);
    load("/" + r.tic + "?mode=" + mode)
      .then((j) => {
        if (live) {
          setData(j);
          setPeriod(
            j.periods.find((p: Row) => r.local.includes(p.period))?.period ||
              j.periods[0]?.period,
          );
        }
      })
      .catch((e) => setErr(String(e)));
    return () => {
      live = false;
    };
  }, [mode, r]);
  useEffect(() => {
    let live = true;
    setFactor(undefined);
    if (cut)
      load("/" + r.tic + "?as_of=" + cut)
        .then((j) => {
          if (live) setFactor(j.factor);
        })
        .catch((e) => setErr(String(e)));
    return () => {
      live = false;
    };
  }, [cut, r]);
  const p = data?.periods.find((x: Row) => x.period === period),
    f = cut ? factor : data?.factor;
  const link = "/studio?" + new URLSearchParams({ company: r.name });
  return (
    <div className="veil" onClick={close}>
      <div className="panel" onClick={(e) => e.stopPropagation()}>
        <button style={{ float: "right" }} onClick={close}>
          关闭 ×
        </button>
        <small>
          {r.tic}　/　{r.segment}
        </small>
        <h1>
          {r.name}　<small>{r.level}</small>
        </h1>
        <p>
          待补充或核实　
          {r.gaps.join("、") || "当前检查项齐备，仍需核对逐期缺口"}
        </p>
        {r.signal && (
          <article>
            <h3>
              {r.signal.period} 单季 · {r.signal.metric}
            </h3>
            <p>
              {r.signal.formula} = {r.signal.value}（阈值 {r.signal.threshold}）
              <br />
              历史信号，需查经营披露与反证。
            </p>
            <a
              className="primary"
              href={
                link +
                "&" +
                new URLSearchParams({
                  period: r.signal.period,
                  signal:
                    "营业收入、净利润和经营现金流同比变化如何？请核验" +
                    r.signal.metric +
                    "，查找解释与反证。",
                })
              }
            >
              进入补充调查 ↗
            </a>
          </article>
        )}
        <h2>覆盖与定位</h2>
        <p>
          三表联合 {range(r.joint)}　/　本地核验 {range(r.local)}
          <br />
          项目表证据 {r.projects} · 研报 {r.reports.join("、") || "暂无"} ·
          同细分候选 {r.peers.join("、") || "暂无"}
        </p>
        {Object.entries<Row>({
          利润表: r.tables.income,
          资产负债表: r.tables.balance,
          现金流量表: r.tables.cashflow,
          本地季度: r.local,
          财报: r.pdf,
          MinerU: r.miner,
          经营索引: r.indexed || [],
        }).map(([k, v]) => (
          <details key={k}>
            <summary>
              {k}　{v.length}
            </summary>
            <small>{v.join(" · ") || "未核实或未挂载"}</small>
          </details>
        ))}
        <h2>双源对照 · 合并口径</h2>
        {err}
        <p>
          本期原表与 Quant
          最新留存版本分别列示。财务时点以期末为准，差异不自动合并。TTM
          仅列流量及利润率，跨修订期间仅供核对。
        </p>
        <select value={mode} onChange={(e) => setMode(e.target.value)}>
          {Object.entries(modes).map(([k, v]) => (
            <option key={k} value={k}>
              {v}
            </option>
          ))}
        </select>{" "}
        {p ? (
          <>
            <select value={period} onChange={(e) => setPeriod(e.target.value)}>
              {data?.periods.map((x: Row) => (
                <option key={x.period}>{x.period}</option>
              ))}
            </select>
            <p>
              Quant 公告日 / 更新日　
              {Object.entries<Row>(p.dates)
                .map(([k, v]) => k + " " + v.join(" / "))
                .join(" · ") || "未知"}
            </p>
            {p.cells.map((c: Row) => (
              <details key={c.key}>
                <summary>
                  {c.key}　{c.state}　{c.chem?.value ?? "—"} /{" "}
                  {c.quant?.value ?? "—"} {c.chem?.unit || c.quant?.unit}
                </summary>
                {[c.chem, c.quant].map(
                  (v, i) =>
                    v && (
                      <div key={i}>
                        {i ? "Quant" : "原表"} · {v.formula}
                        {v.operands.map((o: Row, j: number) => (
                          <p key={j}>
                            {o.period} {o.metric} {o.value} 元　{o.source}{" "}
                            {o.page_num
                              ? "第 " + o.page_num + " 页"
                              : o.dates?.join(" / ")}
                          </p>
                        ))}
                      </div>
                    ),
                )}
              </details>
            ))}
          </>
        ) : (
          <p>{data ? "无可用财务记录，需补三表和附注" : "读取中…"}</p>
        )}
        <h2>P7 财务因子 · 单独按可见日过滤</h2>
        <input
          type="date"
          value={cut}
          onChange={(e) => setCut(e.target.value)}
        />
        <p>
          {f ? (
            <>
              {f.period} · 可见于 {f.visible}
              <br />
              经营现金流 TTM {yuan(f.operating_cash_ttm)} 元 · 购建支出 TTM{" "}
              {yuan(f.capex_ttm)} 元 · 合并净利润 TTM {yuan(f.net_profit_ttm)}{" "}
              元<br />
              负应计比率 {f.negative_accruals} · 自由现金流资产比{" "}
              {f.fcf_to_assets}
            </>
          ) : (
            "无可见联合快照"
          )}
          <br />
          仅本栏按日期回看。P7
          按公告和更新后交易日延迟；历史修订不全，不支持严格回测。
        </p>
        {r.local.length > 0 && (
          <a className="primary" href={link}>
            打开企业工作台 ↗
          </a>
        )}
      </div>
    </div>
  );
}
