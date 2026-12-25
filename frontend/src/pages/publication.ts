// Print only the selected report snapshot. No live dashboard data or model calls.
const safe = (s: string) =>
  s
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
const num = (s: string) => Number(s.replaceAll(",", ""));
function bars(labels: string[], values: number[], suffix = "", bridge = false) {
  if (!values.length || values.some((x) => !Number.isFinite(x))) return "";
  const n = values.length,
    w = 650 / n;
  const steps = values.map((v, i) =>
    bridge && i > 0 && i < n - 1
      ? values.slice(0, i).reduce((a, b) => a + b, 0)
      : 0,
  );
  const ends = steps.map((s, i) => s + values[i]);
  const max = Math.max(0, ...ends),
    min = Math.min(0, ...ends);
  const y = (x: number) => 34 + (108 * (max - x)) / (max - min || 1);
  return (
    '<svg viewBox="0 0 670 182" role="img" aria-label="' +
    safe(labels.join("、")) +
    '"><path stroke="#9dafbb" d="M10 ' +
    y(0) +
    'h650"/>' +
    values
      .map((v, i) => {
        const x = 10 + w * (i + 0.5),
          top = y(Math.max(steps[i], ends[i])),
          height = Math.abs(y(steps[i]) - y(ends[i]));
        const color =
          bridge && i > 0 && i < n - 1
            ? v < 0
              ? "#c45839"
              : "#148779"
            : i === n - 1
              ? "#11796e"
              : "#294e70";
        return (
          '<g text-anchor="middle" font-size="13"><rect fill="' +
          color +
          '" x="' +
          (x - w * 0.24) +
          '" y="' +
          top +
          '" width="' +
          w * 0.48 +
          '" height="' +
          height +
          '"/><text x="' +
          x +
          '" y="' +
          (v < 0 ? top + height + 15 : top - 7) +
          '" font-weight="bold">' +
          (v > 0 && bridge && i > 0 && i < n - 1 ? "+" : "") +
          v.toFixed(2) +
          suffix +
          '</text><text x="' +
          x +
          '" y="179">' +
          safe(labels[i]) +
          "</text></g>"
        );
      })
      .join("") +
    "</svg>"
  );
}
const css = `
@page{size:A4;margin:0}*{box-sizing:border-box}body{margin:0;background:#dbe3e8;font:14px/1.7 "Microsoft YaHei","PingFang SC",sans-serif;color:#20354a;print-color-adjust:exact;-webkit-print-color-adjust:exact}
main{width:210mm;min-height:296mm;padding:13mm 15mm 11mm;background:white;margin:16px auto;display:flex;flex-direction:column;break-after:page}main:last-child{break-after:auto}
header,footer{display:flex;justify-content:space-between;align-items:center;color:#40617b;font-size:12px}header{border-bottom:3px solid #143951;padding-bottom:10px;margin-bottom:22px}b{color:#08786e}header b{font:700 19px Georgia;letter-spacing:1px}footer{margin-top:auto;border-top:1px solid #afbec9;padding-top:9px}
h1{font-size:28px;line-height:1.42;margin:10px 0 18px;color:#113554}h2{font-size:17px;margin:19px 0 8px;border-left:4px solid #168277;padding-left:10px;line-height:1.25;break-after:avoid}p{margin:7px 0;text-align:justify;overflow-wrap:anywhere}small,aside{font-size:12px;color:#567086}aside{margin:8px 0 16px}svg{width:100%;fill:#20354a}figure{margin:12px 0;break-inside:avoid}
section{display:flex;gap:16px}section>*{flex:1;min-width:0}section svg text{font-size:21px}
table{width:100%;border-collapse:collapse;font-size:12px;line-height:1.48}th,td{padding:5px;text-align:right;border-bottom:1px solid #dbe5ea}td:first-child,th:first-child{text-align:left}th{background:#173955;color:white}tr:nth-child(odd){background:#f1f6f8}
article{padding:10px 16px;background:#eef6f4;border-top:2px solid #168277;margin:12px 0}
ol{padding-left:21px;border-left:2px solid #158378;list-style:none;margin:18px 6px}li{position:relative;margin:14px 0}li:before{content:"";position:absolute;left:-27px;top:7px;width:10px;height:10px;border-radius:50%;background:#158378}li small{display:block}
address{font-size:12px;font-style:normal;line-height:1.95}sup{color:#14766c;font-size:10px}nav{text-align:center;padding:10px;background:#173955;color:white;position:sticky;top:0;z-index:1}
main:nth-of-type(2) svg{max-height:142px}main:nth-of-type(2){font-size:13px;line-height:1.52}main:nth-of-type(2) p{margin:5px 0}main:nth-of-type(3) td{padding:2px 5px}main:nth-of-type(3) table{line-height:1.35}@media print{nav{display:none}main{margin:0}body{background:white}}
`;
export function publication(md: string, status: string) {
  const [intro, ...chunks] = md.replaceAll("\r", "").trim().split(/^## /m);
  const [title, meta] = intro.trim().split(/\n+/);
  if (!title?.startsWith("# ") || !meta?.includes("年报回顾")) return "";
  const [company, ...headline] = title.slice(2).split("｜");
  const parts = new Map(
    chunks.map((c) => [
      c.split("\n")[0].trim(),
      c.slice(c.indexOf("\n")).trim(),
    ]),
  );
  const get = (key: string) => parts.get(key) || "";
  const rich = (s: string) =>
    safe(s).replace(/\[([\d,]+)\]/g, "<sup>[$1]</sup>");
  const prose = (s: string) =>
    s
      .split(/\n+/)
      .filter(Boolean)
      .map((x) => "<p>" + rich(x) + "</p>")
      .join("");
  const heading = (s: string) => "<h2>" + safe(s) + "</h2>";
  const chapter = (s: string) => (get(s) ? heading(s) + prose(get(s)) : "");
  const cover =
    "<b>" +
    safe(company) +
    "　/　" +
    safe(meta) +
    "</b><h1>" +
    safe(headline.join("｜")) +
    "</h1>";
  const pages: string[] = [];
  const source = get("数据来源");
  const event = get("项目进展与建设证据");
  if (event) {
    const rows = event
      .split("\n")
      .filter((l) => /^\|\s*\d{4}/.test(l))
      .map((l) => l.split("|").map((x) => x.trim()));
    pages.push(
      cover +
        chapter("核心观点") +
        heading("历史披露时间线") +
        "<ol>" +
        rows
          .map(
            ([, year, content, src]) =>
              "<li><b>" +
              safe(year) +
              "</b>　" +
              rich(content) +
              "<small>" +
              rich(src || "") +
              "</small></li>",
          )
          .join("") +
        "</ol><aside>仅列可定位披露。未列期间不代表项目暂停。</aside>",
    );
    pages.push(
      "<h1>项目兑现条件与风险</h1>" +
        chapter("产业链与财务影响") +
        chapter("后续观察与风险"),
    );
  } else {
    const data = get("合并财务摘要");
    if (!data) return "";
    const tables = [...data.matchAll(/(?:^\|.*\n?)+/gm)].map((m) =>
      m[0]
        .trim()
        .split("\n")
        .filter((l) => !l.startsWith("|---"))
        .map((l) =>
          l
            .split("|")
            .slice(1, -1)
            .map((x) => x.trim()),
        ),
    );
    if (tables.length !== 3) return "";
    const values = (i: number, k: string) =>
      tables[i]
        .find((r) => r[0] === k)
        ?.slice(1)
        .map((s) => num(s.split(" ")[0].replace("%", ""))) || [];
    const q = tables[1][0].slice(1);
    const graph = (title: string, content: string) =>
      content ? "<figure>" + heading(title) + content + "</figure>" : "";
    pages.push(
      cover +
        chapter("核心观点") +
        "<section>" +
        graph("单季营业收入 · 亿元", bars(q, values(1, "营业收入"))) +
        graph("单季合并净利润 · 亿元", bars(q, values(1, "合并净利润"))) +
        "</section>" +
        graph("单季度毛利率", bars(q, values(1, "毛利率"), "%")) +
        "<aside>来源　当年合并报表，单季流量按累计数差分。明细及来源见财务附表。</aside>" +
        chapter("经营展望与风险"),
    );
    const segment = get("分业务盈利与经营驱动");
    const items = [
      ...segment.matchAll(
        /^(.+?)\s+抵销前收入 ([\d,.]+) 亿元，毛利率 ([\d.]+)%。$/gm,
      ),
    ];
    const names = items.map((m) => m[1].replace(/系列$/, ""));
    const cash = get("盈利质量与资本开支");
    const delta = cash.match(
      /经营现金流变动贡献([-\d,.]+)亿元，购建支出变化贡献([-\d,.]+)亿元/,
    );
    const f = values(2, "自由现金流").slice(-2);
    let waterfall = "";
    if (
      delta &&
      f.length === 2 &&
      Math.abs(f[0] + num(delta[1]) + num(delta[2]) - f[1]) < 0.025
    )
      waterfall = graph(
        "自由现金流变动桥 · 亿元",
        bars(
          ["上年", "经营现金流变化", "购建支出变化", "本年"],
          [f[0], num(delta[1]), num(delta[2]), f[1]],
          "",
          true,
        ),
      );
    pages.push(
      "<h1>业务结构与盈利质量</h1>" +
        heading("分业务盈利与经营驱动") +
        (items.length
          ? "<table><tr><th>业务</th><th>抵销前收入（亿元）</th><th>毛利率</th></tr>" +
            items
              .map(
                (m, i) =>
                  "<tr><td>" +
                  safe(names[i]) +
                  '</td><td style="background:linear-gradient(to right,#c5e9e3 ' +
                  (100 * num(m[2])) /
                    Math.max(...items.map((x) => num(x[2])), 1) +
                  '%,transparent 0)">' +
                  m[2] +
                  "</td><td>" +
                  m[3] +
                  "%</td></tr>",
              )
              .join("") +
            "</table>"
          : "") +
        prose(
          segment
            .split("\n")
            .filter((x) => !items.some((m) => m[0] === x))
            .join("\n"),
        ) +
        chapter("盈利质量与资本开支") +
        waterfall,
    );
    pages.push(
      "<h1>合并财务附表</h1>" +
        data
          .replace(/(?:^\|.*\n?)+/gm, "")
          .split("\n")
          .filter((x) => x && !x.startsWith("###"))
          .map((x) => "<small>" + safe(x) + " </small>")
          .join("") +
        tables
          .map(
            (t, i) =>
              heading(["年度业绩", "单季度表现", "现金流与投资"][i]) +
              "<table>" +
              t
                .map(
                  (r, j) =>
                    "<tr>" +
                    r
                      .map((x) =>
                        j
                          ? "<td>" + rich(x) + "</td>"
                          : "<th>" + safe(x) + "</th>",
                      )
                      .join("") +
                    "</tr>",
                )
                .join("") +
              "</table>",
          )
          .join(""),
    );
  }
  if (source) {
    const refs =
      heading("数据来源与原始页码") +
      "<address>" +
      rich(source).replaceAll("\n", "<br>") +
      "</address>";
    if (event) pages[1] += refs;
    else pages.push("<h1>财报引用索引</h1>" + refs);
  }
  return (
    '<!doctype html><html lang="zh"><meta charset="UTF-8"><title>' +
    safe(title.slice(2)) +
    "</title><style>" +
    css +
    "</style><body><nav>打印或保存 PDF　·　Ctrl / ⌘ + P　·　A4 原始比例，关闭浏览器页眉页脚</nav>" +
    pages
      .map(
        (p, i) =>
          "<main><header><b>ChemInvest</b>化工行业研究　 /　" +
          safe(company) +
          "　 /　" +
          safe(meta.slice(0, 4)) +
          "</header><div>" +
          p +
          "</div><footer><span>" +
          safe(status) +
          "　·　历史研究，非投资建议</span><span>0" +
          (i + 1) +
          "　/　0" +
          pages.length +
          "</span></footer></main>",
      )
      .join("") +
    "</body></html>"
  );
}
