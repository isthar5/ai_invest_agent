# ChemInvest · 化工行业智能投研工作台

**Evidence-driven financial research for the chemical industry**

从一个经营问题出发，查阅财报、复算指标、追踪项目，最后交付一份能回到原文核对的研究报告。

[快速开始](#快速开始) · [工作台](#研究工作台) · [研究方法](#研究方法) · [数据与隐私](#数据与隐私)

## 能用它研究什么？

| 研究问题 | 系统如何调查 |
| --- | --- |
| 收入增长，为什么归母利润反而下降？ | 拆解收入、成本和毛利变化，回查分产品盈利、销量、价格及管理层解释。 |
| 经营现金流高于利润，是回款改善吗？ | 对照合并净利润与现金流调节表，区分非现金项目、存货和经营性往来。 |
| 新材料项目已经转固，是否开始贡献利润？ | 对照历年投资承诺、在建工程和投产披露，分别记录计划、建设、转固、商业投产和收益证据。 |
| 账面资金不足以覆盖短债，是否依赖续贷？ | 核对到期结构、受限资金和可用授信，保留不能由覆盖率单独确定的判断。 |

项目聚焦化工企业。开发中使用过万华化学、云天化、卫星化学等企业的公开披露。**仓库不附带企业财报、研究数据库或可直接使用的知识库**，实际覆盖取决于本地资料。

## 研究工作台

通过 Studio 选择企业、报告期间和研究目标。可以查看工具执行进度、证据、计算输入、模型用量及估算费用，刷新后从任务历史继续查看结果。

| 模式 | 用途 | 运行条件 |
| --- | --- | --- |
| Local | 财务查询与确定性计算 | 已配置本地财务数据，无模型费用 |
| Quick Research | 快速解读财务变化 | 服务端模型配置及预算 |
| Deep Research | 围绕竞争性解释调查支持材料和反证 | 目前优先支持一至三季度 |
| Full Report | 财报点评、重大事件点评或通用经营与信用研究 | 已接入的年度报告，项目点评还需要项目轨迹 |

**从调查到交付**　正式报告按核心观点、业务驱动、现金流和风险组织。展开研究底稿可以核对调查方向、假设、证据缺口及原文。支持 Markdown 编辑和本地保存、PDF 原文定位，以及新点评报告的 A4 图文打印。

![ChemInvest 图文研报示例，使用合成数据](docs/images/report-preview.png)

*上图由仓库中的排版组件渲染。企业和全部数值均为虚构，仅演示季度趋势、业务结构及自由现金流变动桥。*

## 研究方法

- **金融双路径检索**　精确数值优先查结构化事实，经营解释回查年报和附注。复用 Qdrant、Dense / Sparse 混合召回与可选 BGE 重排。
- **确定性财务计算**　Python 处理累计值差分、同比环比、TTM、盈利能力和偿债分析。区分合并、归母与扣非归母口径，保留公式、输入和来源。缺失数据不填零。
- **主动研究**　Research Agent 根据目标和证据缺口规划调查，Context Engine 按任务组织材料。SQLite 保存任务及检查点，SSE 同步进度。支持协作式取消及有条件恢复。
- **跨期记忆**　以对象轨迹和事件记忆组织产品、业务板块及工程项目。区分报告期间和披露时间。缺失观测不代表项目终止。
- **行业覆盖管理**　可选只读接入 Quant V5，查看企业数据缺口、财务指标及研究入口。同行比较需核实业务结构和原料路线。
- **变化检测**　PELT、Binary Segmentation、Page-Hinkley、ADWIN 等作为可选调查线索。统计信号本身不能证明经营原因。

```mermaid
flowchart LR
    A[React Studio] --> B[FastAPI / Workflow]
    B --> C[Research Agent]
    C <--> D[Research State / Context Engine]
    C --> E[财务计算与检索工具]
    E --> F[财报 / Qdrant / SQLite]
    E --> G[项目轨迹与事件记忆]
    F --> H[证据注册表]
    G --> H
    H --> C
    C --> I[报告蓝图与研究底稿]
    I --> A
```

### 源码导航

| 模块 | 入口 |
| --- | --- |
| Studio 与任务管理 | [前端](frontend/src/pages/Studio.tsx) · [任务 API](app/api/studio_tasks.py) |
| 研究循环与上下文 | [Research](app/agent/research.py) · [Context](app/agent/research_context.py) |
| 可信计算与绑定 | [季度状态](app/agent/quarter_state.py) · [财务口径](app/agent/research_binding.py) |
| 时序研究 | [项目事件](app/agent/project_events.py) · [变化检测](app/agent/temporal_detection.py) |
| 研报交付 | [研究蓝图](scripts/report_blueprint.py) · [图文排版](frontend/src/pages/publication.ts) |

项目参考了 FinGEAR、FINCARDS、RAGChecker、RARR 的检索和证据验证思路，以及 VideoAgent、ByteTrack、EventMemAgent 等项目的对象关联和记忆机制。部分方法仅用于对照实验。详见[时序模块来源及许可](third_party/temporal/README.md)。

## 快速开始

### 最小开发环境

使用 Python 3.12 和 Node.js 24。基础 API、路由和测试不需要模型密钥。以下命令从仓库根执行。Windows PowerShell 用 `.venv\Scripts\Activate.ps1` 激活，或直接调用 `.venv\Scripts\python.exe`。

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt -c requirements-lock.txt
python -m pip check
python -m pytest tests -q
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

在另一个终端启动前端。开发代理指向本地 8000 端口。

```bash
cd frontend
npm ci --ignore-scripts
npm run build
npm run dev
```

访问 http://localhost:5173 。页面企业资料及部分流程来自演示数据。GET /health 只检查进程。GET /ready 检查 Redis、Qdrant 非空集合及命名向量、金融库五张表、模型密钥配置、FastEmbed 和 SQL 解析器，缺项返回 503。它不下载权重、不验证密钥有效性，也不保证实际检索效果。

### 按需启用业务依赖

- 将 .env.example 中所需变量写入本地 .env，勿覆盖已有配置。主 API 使用 app.config.settings.Settings 加载环境。独立脚本请在进程环境中显式设置变量。
- 复用已有服务时先运行 `python -m scripts.check_infra`。该命令只读检查 Redis、金融表及 Qdrant 集合，用一条已有向量做双路查询，不输出原文、不调用模型。缺表、缺集合、样本缺向量或查询未命中均返回非零。模型依赖另看 /ready。
- 新环境运行 `docker compose up -d --wait`，停止用 `docker compose stop`。独立命名卷默认空，启动不会导入语料。若 6379、6333、6334 已占用，请复用原服务或分别改 REDIS_PORT、QDRANT_PORT、QDRANT_GRPC_PORT 并同步 MEMORY_REDIS_URL。TEXT2SQL_REDIS_URL 默认继承它。
- 默认 REST 6333，只有映射 gRPC 端口后才设置 QDRANT_PREFER_GRPC=true。finance_reports 需要 512 维 Cosine dense_vector 以及 bm25。已有库禁止重建。工作流总超时 WORKFLOW_TIMEOUT 默认 120 秒。事件以 workflow_failed 或 workflow_complete 标识结果，done 仅表示连接结束。
- 检索和可选重排依赖见 requirements-optional.txt。它们不在基础环境锁定范围内。模型需另行准备。量化训练、采集和 PDF 批处理工具不属于最小启动范围。
- 金融库默认只读打开 data/chemical_stocks.db。用 python -m scripts.import_csv_to_text2sql 从 data/csv 导入，或指定 TEXT2SQL_CSV_DIR 和全新 TEXT2SQL_IMPORT_PATH。暂存完成才通过同文件系统硬链接发布，不覆盖旧文件。缺 CSV 会跳过对应表，需核对行数、表和字段后再切换 TEXT2SQL_DB_URL。切回旧库时恢复环境变量并重启服务。不要把未经核验的数据用于报告。
- Go 调度器为独立模拟执行入口，基础 API 无需启动它。两个 Go 模块可在各自目录执行 go test -mod=readonly ./... 进行编译检查。
- 依赖锁来自 Windows Python 3.12 环境。基础 CI 使用同一约束安装。更新版本时在干净虚拟环境复测并更新锁。

---

### 启用 Studio

1. 按 [.env.example](.env.example) 配置本地环境。季度状态、原件目录和报告目录分别使用 `QUARTERLY_STATE`、`QUARTERLY_REPORT_ROOT` 和 `STUDIO_REPORTS`。时序依赖见 [requirements-temporal.txt](requirements-temporal.txt)。
2. 打开 [Studio](http://localhost:5173/studio)，先用 Local 检查数据和证据定位。
3. 如需付费研究，在服务端配置 `STUDIO_MODEL_CONFIG` 和 `STUDIO_LIVE_TOTAL_RMB`。后者默认 0，代表关闭付费调用，是同一研究库的累计额度。另在界面确认单任务上限。费用按用量估算，以服务商账单为准。

当前 Studio 任务队列采用单进程执行。会话标识不能替代多用户认证。请在受控环境运行，已发出的模型请求可能在取消后仍产生费用。

## 开发进展

| 阶段 | 主要进展 |
| --- | --- |
| M1–M5 | 文档入库、金融表格恢复、混合检索和披露版本处理 |
| M6 | 主动调查、财务工具、证据与结论验证 |
| M7 | 企业研究记忆、对象轨迹、事件分析、季度财务状态 |
| M8.1–M8.5 | 企业研究工作台、行业覆盖、真实模型任务和费用控制 |
| M8.6–M8.7 | 财报及事件点评、研究底稿、图文研报和 PDF 打印首版 |

后续重点为人工复核与版本管理、化工原料及产品价差、供需研究和可解释的盈利情景分析。

## 数据与隐私

不要提交密钥、财报原件、MinerU 解析资产、数据库、模型权重、研究会话或运行日志。请自行准备有权使用的材料。启用外部模型前，确认研究目标、计算结果和相关证据片段可发送给服务商。

本项目用于研究与技术探索。自动生成内容需要人工复核，不构成投资建议、信用评级或交易指令。
