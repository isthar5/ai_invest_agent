from app.retrieval.hybrid import QDRANT_PAYLOAD_FIELDS, hybrid_search
from app.retrieval.financial import (
    COMPUTED_REQUIREMENT,
    evidence_notice,
    evidence_requirement,
    evidence_status,
    focus,
    lookup,
    pin,
    withheld,
)
from app.retrieval.evidence import adjustment_reason, build_evidence_cards, response_evidence
from app.retrieval.intent import parse_query_intent
from app.retrieval.terms import match_terms
from app.retrieval.reranker import Reranker
from app.retrieval.mmr import mmr
from app.retrieval.embedder import dense_model
from app.config.stock_pool import CHEMICAL_STOCK_POOL
from qdrant_client.http import models as qmodels
from app.utils.tracer import Tracer
from app.utils.citation import add_citation
from qdrant_client import QdrantClient
from openai import AsyncOpenAI
from app.config.settings import settings
from app.agent.prompt_builder import PromptBuilder
from app.agent.context_manager import get_context_manager
import asyncio
import re
from typing import List, Optional, Dict, Any

# 初始化客户端
client = QdrantClient(**settings.qdrant_options())

llm_client = AsyncOpenAI(
    api_key=settings.DEEPSEEK_API_KEY,
    base_url=settings.DEEPSEEK_BASE_URL,
)

COLLECTION_NAME = settings.COLLECTION_NAME


from datetime import datetime

CURRENT_DATE = datetime.now().strftime("%Y-%m-%d")
CURRENT_YEAR = datetime.now().year

# ==================== 量化信号格式化 ====================
def format_quant_signal_for_llm(quant_result) -> str:
    """
    将量化信号格式化为 LLM 可读的文本
    """
    if not quant_result:
        return "暂无量化信号"

    if isinstance(quant_result, str):
        return quant_result

    if isinstance(quant_result, dict):
        # 个股信号
        if "stock" in quant_result and "score" in quant_result:
            signal_icon = "🔴" if quant_result.get("signal") == "SELL" else "🟢" if quant_result.get("signal") == "BUY" else "🟡"
            return f"""
{signal_icon} **量化信号 - {quant_result.get('name', quant_result.get('stock'))}**
- 预测收益率: {quant_result.get('score', 0):.2%}
- 信号强度: {quant_result.get('signal', 'NEUTRAL')}
- 趋势: {quant_result.get('trend', 'unknown')}
- 模型解释: {quant_result.get('explanation', '暂无')[:150]}
"""

        # 行业概览
        if "top_5" in quant_result:
            top_text = "\n".join([
                f"  {i+1}. {s['stock']}: {s['pred']:.2%}"
                for i, s in enumerate(quant_result.get('top_5', [])[:3])
            ])
            return f"""
 **量化引擎 - {quant_result.get('industry', '化工')}行业扫描**
- 数据日期: {quant_result.get('date', 'N/A')}
- 最佳股票: {quant_result.get('best_stock', {}).get('stock', 'N/A')}
  (预测收益 {quant_result.get('best_stock', {}).get('prediction_5d_return', 0):.2%})
- Top 3 机会:
{top_text}
- 万华化学: {quant_result.get('wanhua', {}).get('prediction_5d_return', 0):.2%}
- 模型解释: {quant_result.get('explanation', '暂无')[:200]}
"""

        if "msg" in quant_result:
            return quant_result["msg"]

    if isinstance(quant_result, list):
        # Top stocks list
        text = "📊 **量化选股 Top 列表**\n"
        for i, stock in enumerate(quant_result[:5]):
            text += f"  {i+1}. {stock['stock']}: 得分 {stock.get('score', 0):.2%}, 信号 {stock.get('signal', 'N/A')}\n"
        return text

    return str(quant_result)[:500]


# ==================== 生成回答（流式）v2 ====================
def evidence_context(context_docs, width, requirement=""):
    """The evidence as text for generation.

    Every verified cell is in it, then passages up to five items in all: a question
    may verify more cells than that, and each answers part of it.

    Under a requirement, the facts of the question did not all pass: every passage then
    loses its figures, and only a verified cell keeps its amounts, marked 已核验. The
    requirement stands first, where the trimming of the context manager cannot reach it.
    """
    numbered = list(enumerate(context_docs, 1))
    verified = [(i, doc) for i, doc in numbered if doc.payload.get("selected_fact")]
    passages = [(i, doc) for i, doc in numbered if not doc.payload.get("selected_fact")]
    # Hydration already ordered the sources. Keep citation indices stable, even
    # when a second report used by a calculation follows explanatory passages.
    chosen = (
        numbered
        if requirement
        else verified + passages[: max(0, 5 - len(verified))]
    )
    lines = []
    for i, doc in chosen:
        payload = doc.payload
        cell = bool(payload.get("selected_fact"))
        text = payload.get("text") or payload.get("content") or ""
        if requirement and not cell:
            text = withheld(text)
        source = payload.get("source", "未知")
        year = payload.get("year", "未知")
        head = f"来源: {source} ({year})"
        if payload.get("page_num"):
            head += f" · 第 {payload['page_num']} 页"  # where the reader may check
        if payload.get("section"):
            head += f" · {payload['section']}"
        mark = "已核验 " if cell else ""
        lines.append(f"[{i}] {mark}{head}\n{text[:width]}\n")
    context = "\n---\n".join(lines)
    if context:
        context = (
            "请在每项结论后引用对应的文档编号 [N]。区分年报明确披露的原因与根据数据作出的推断，"
            "并说明推断依据。证据不足时说明无法确定原因。\n\n" + context
        )
    # A cell that carries a computed figure: it is taken as it is, not worked out again.
    if any(doc.payload.get("computed") for _, doc in verified):
        context = COMPUTED_REQUIREMENT + "\n\n" + context
    return requirement + "\n\n" + context if requirement else context


async def generate_answer_stream(
    query,
    context_docs,
    quant_signal,
    memory_context: Dict[str, Any] = None,
    *,
    requirement: str = "",
):
    """使用 PromptBuilder + ContextManager 构造 messages"""
    context_str = evidence_context(context_docs, 800, requirement)
    quant_text = format_quant_signal_for_llm(quant_signal)

    messages = PromptBuilder.build_messages(
        query=query,
        memory_context=memory_context or {},
        rag_context=context_str,
        quant_context=quant_text,
        recent_turns=5 if memory_context else 0,
        include_summary=bool(memory_context),
        include_preferences=bool(memory_context),
        include_history=bool(memory_context),
    )

    cm = get_context_manager()
    messages = cm.fit_messages(
        messages, rag_context=context_str, quant_context=quant_text
    )

    try:
        response = await llm_client.chat.completions.create(
            model="deepseek-chat",
            messages=messages,
            temperature=0.3,
            max_tokens=2000,
            stream=True,
        )
        return response
    except Exception:

        async def fallback_stream():
            yield "LLM 调用失败，请稍后重试。"

        return fallback_stream()


# ==================== 生成回答（非流式）v2 ====================
async def generate_answer(
    query,
    context_docs,
    quant_signal,
    memory_context: Dict[str, Any] = None,
    *,
    strict: bool = False,
    requirement: str = "",
) -> str:
    """使用 PromptBuilder + ContextManager 构造 messages"""
    context_str = evidence_context(context_docs, 600, requirement)
    quant_text = format_quant_signal_for_llm(quant_signal)

    messages = PromptBuilder.build_messages(
        query=query,
        memory_context=memory_context or {},
        rag_context=context_str,
        quant_context=quant_text,
        recent_turns=5 if memory_context else 0,
        include_summary=bool(memory_context),
        include_preferences=bool(memory_context),
        include_history=bool(memory_context),
    )

    cm = get_context_manager()
    messages = cm.fit_messages(
        messages, rag_context=context_str, quant_context=quant_text
    )

    try:
        response = await llm_client.chat.completions.create(
            model="deepseek-chat", messages=messages, temperature=0.3, max_tokens=1500
        )
        answer = response.choices[0].message.content
        return answer
    except Exception as e:
        if strict:
            raise
        return f"LLM 调用失败: {e}\n\n量化信号: {quant_text[:300]}"


# ==================== 意图识别 ====================
def classify_intent(query: str) -> str:
    """
    意图识别（基于关键词匹配，兼顾响应速度）。
    """
    quant_keywords = [
        "买",
        "卖",
        "走势",
        "股票",
        "行情",
        "预测",
        "建议",
        "信号",
        "收益",
    ]
    rag_keywords = ["年报", "财报", "报告", "披露", "公告", "研报"]

    if any(k in query for k in quant_keywords):
        return "quant"
    if any(k in query for k in rag_keywords):
        return "rag"
    return "hybrid"


# ==================== 工具函数 ====================
def extract_year_from_query(query: str) -> Optional[int]:
    m = re.search(r"(20\d{2})", query)
    if not m:
        return None
    try:
        return int(m.group(1))
    except Exception:
        return None


def extract_company_from_query(query: str) -> tuple[Optional[str], Optional[str]]:
    for code, info in CHEMICAL_STOCK_POOL.items():
        name = info.get("name")
        if not name:
            continue
        if name in query or str(code) in query:
            ticker = f"{code}.SH" if str(code).startswith("6") else f"{code}.SZ"
            return name, ticker
    return None, None


def build_query_filter(query: str):
    must = []
    intent = parse_query_intent(query)
    years = list(intent.years)
    year = years[0] if years else None
    if len(years) > 1:
        must.append(
            qmodels.FieldCondition(key="year", match=qmodels.MatchAny(any=years))
        )
    elif year is not None:
        must.append(
            qmodels.FieldCondition(key="year", match=qmodels.MatchValue(value=year))
        )

    names = list(intent.companies)
    company = names[0] if len(names) == 1 else None
    if len(names) > 1:
        must.append(
            qmodels.FieldCondition(key="company", match=qmodels.MatchAny(any=names))
        )
    elif company is not None:
        must.append(
            qmodels.FieldCondition(
                key="company", match=qmodels.MatchValue(value=company)
            )
        )

    return qmodels.Filter(must=must) if must else None


async def multi_query_expansion(query: str) -> List[str]:
    """Expand finance questions with the report sections named by their intent."""
    queries = [query]
    intent = parse_query_intent(query)
    if "走势" in query:
        queries.append(query.replace("走势", "未来行情预测"))
    if "怎么看" in query:
        queries.append(query.replace("怎么看", "深度价值分析"))
    if "管理层讨论与分析" in intent.sections:
        queries.append(f"{query} 第三节 管理层讨论与分析 主要业绩驱动因素")
    if "风险因素" in intent.sections:
        queries.append(
            f"{query} 风险因素 可能面对的风险 重大风险提示 安全环保风险 市场风险"
        )
    return list(dict.fromkeys(queries))


def multi_query_fusion(results_list: List[List[tuple]], k=60):
    """RRF 融合来自不同查询的结果。"""
    fused_scores = {}
    for results in results_list:
        for rank, (doc_id, info) in enumerate(results):
            score = 1 / (k + rank + 1)
            if doc_id not in fused_scores:
                fused_scores[doc_id] = info.copy()
                fused_scores[doc_id]["score"] = 0
            fused_scores[doc_id]["score"] += score
    return sorted(fused_scores.items(), key=lambda x: x[1]["score"], reverse=True)


async def smart_retrieval(query, limit=5):
    """Run structured and semantic paths according to one shared query intent."""
    intent = parse_query_intent(query)
    query_filter = build_query_filter(query)

    exact = []
    if settings.ENABLE_FINANCIAL_FACTS and intent.retrieval_mode in (
        "structured",
        "hybrid",
    ):
        exact = await asyncio.to_thread(lookup, client, COLLECTION_NAME, query)

    # An exact-only answer is sufficient. Hybrid questions always retain the
    # explanatory passage path, while failed fact lookups fall back to passages.
    has_missing_facts = any(
        info.get("metadata", {}).get("pending") for _, info in exact
    )
    need_semantic = (
        intent.retrieval_mode in ("semantic", "hybrid")
        or not exact
        or has_missing_facts
    )
    sorted_results = []
    if need_semantic:
        expanded_queries = await multi_query_expansion(query)
        tasks = [
            hybrid_search(q, limit=limit * 2, method="rrf", query_filter=query_filter)
            for q in expanded_queries
        ]
        search_results = await asyncio.gather(*tasks)
        fused_results_list = [res[0] for res in search_results]
        sorted_results = multi_query_fusion(fused_results_list)

        if len(sorted_results) < limit:
            fused_weighted, _, _ = await hybrid_search(
                query,
                limit=limit * 2,
                method="weighted",
                weights=None,
                query_filter=query_filter,
            )
            existing_ids = {doc_id for doc_id, _ in sorted_results}
            for doc_id, info in fused_weighted:
                if doc_id not in existing_ids:
                    sorted_results.append((doc_id, info))
                    existing_ids.add(doc_id)

        # Vector ranking can miss a uniquely named chapter. For bounded entity/year
        # queries, add passages whose stored section matches the parsed report intent.
        structured_sections = await asyncio.to_thread(
            section_candidates,
            client,
            COLLECTION_NAME,
            intent,
            query_filter,
            min(12, max(8, limit // 2)),
        )
        existing = {doc_id: info for doc_id, info in sorted_results}
        sorted_results = [
            *structured_sections,
            *[
                (doc_id, info)
                for doc_id, info in existing.items()
                if doc_id not in {key for key, _ in structured_sections}
            ],
        ]
        if intent.retrieval_mode in ("semantic", "hybrid"):
            sorted_results = [
                (doc_id, info)
                for doc_id, info in sorted_results
                if (info.get("metadata") or {}).get("type") != "facts"
            ]

        if len(intent.companies) > 1:
            # Give each company a retrieval budget before truncating the shared list.
            for company in intent.companies:
                if any(
                    v["metadata"].get("company") == company for _, v in sorted_results
                ):
                    continue
                filters = qmodels.Filter(
                    must=[
                        *query_filter.must,
                        qmodels.FieldCondition(
                            key="company", match=qmodels.MatchValue(value=company)
                        ),
                        qmodels.FieldCondition(
                            key="type", match=qmodels.MatchValue(value="text")
                        ),
                    ]
                )
                extra, _, _ = await hybrid_search(
                    query, limit=limit, method="rrf", query_filter=filters
                )
                sorted_results.extend(extra)
            sorted_results = select_intent_diverse(sorted_results, intent, limit)

    exact = [(key, dict(info, retrieval_path="structured")) for key, info in exact]
    sorted_results = [
        (key, dict(info, retrieval_path="semantic")) for key, info in sorted_results
    ]
    return pin(exact, sorted_results, limit) if exact else sorted_results[:limit]


TOPICS = (
    ("产能", r"产能利用率|设计产能|产能结构|生产能力的增减"),
    ("销量", r"销售量|产销量|销量"),
    ("价格", r"售价|价格波动|价格变动"),
    ("偿债", r"偿债能力|流动性风险|到期债务|带息负债"),
    ("债务", r"借款|债券|租赁负债|带息负债"),
    ("资产质量", r"坏账|减值|跌价准备|账龄"),
    ("盈利能力", r"毛利率|净资产收益率|盈利能力"),
)


def topic_hits(intent, text):
    compact = re.sub(r"\s", "", text or "")
    hits = [label for label, pattern in TOPICS
            if label in intent.query and re.search(pattern, compact)]
    # Tables can put numeric columns between a label and the reason in its row.
    narrative = re.sub(r"[\d,，.%％|+\s-]+", "", text or "")
    for metric in intent.metrics:
        if metric in narrative and re.search(
            re.escape(metric) + r".{0,14}(?:变动原因|主要系|原因说明|主要是)", narrative
        ):
            hits.append(metric)
    return hits


def table_prefix(previous, current):
    """Restore only the missing start of a row with a literal chunk overlap."""
    if not previous or not current.get("page_num"):
        return ""
    if any(not current.get(k) or previous.get(k) != current[k]
           for k in ("source", "section", "page_num")):
        return ""
    tail = (previous.get("text") or "").split("\n")[-1]
    text = current.get("text") or ""
    if "|" not in tail or "|" not in text[:80]:
        return ""
    label = tail.split("|", 1)[0].strip()
    offset = tail.find(text[:16])
    if not 0 < offset < len(label) or len(tail) - offset < 16:
        return ""
    if not text.startswith(tail[offset:]) or not tail[:offset].isalpha():
        return ""
    return tail[:offset]


def section_candidates(client, collection, intent, query_filter, limit=20):
    """Fetch matching report sections when vector top-k misses the named chapter.

    The scan is limited to explicit company/year filters from the intent; broad queries
    keep the vector path only. Explanatory queries return passages, while raw fact rows
    remain on the structured path.
    """
    if not intent.sections or not intent.companies or not intent.years:
        return []
    explicit_sections = explicit_section_titles(intent.query)
    requested_sections = tuple(dict.fromkeys((*intent.sections, *explicit_sections)))
    rows, offset = [], None
    while True:
        batch, offset = client.scroll(
            collection,
            scroll_filter=query_filter,
            limit=256,
            offset=offset,
            with_payload=QDRANT_PAYLOAD_FIELDS,
            with_vectors=False,
        )
        rows.extend(batch)
        if offset is None:
            break
    candidates = []
    chunks = {
        (r.payload.get("source"), r.payload.get("chunk_idx")): r
        for r in rows if r.payload and r.payload.get("type") == "text"
    }
    for row in rows:
        payload = getattr(row, "payload", {}) or {}
        index = payload.get("chunk_idx")
        if isinstance(index, int) and payload.get("type") == "text":
            previous = chunks.get((payload.get("source"), index - 1))
            prefix = table_prefix(previous.payload if previous else None, payload)
            if prefix:
                payload = dict(payload, text=prefix + payload["text"],
                               prefix_source_id=str(previous.id), row_prefix=prefix)
        if intent.explain and payload.get("type") not in ("text", "mdna"):
            continue
        section = payload.get("section") or ""
        # Legacy passages retain Markdown headings but lack structured sections.
        if section.startswith("Markdown 字符") or not section:
            headings = re.findall(
                r"(?m)^#{1,6}\s+([^\n]{1,90})", payload.get("text", "")
            )
            section = " > ".join(headings)
            if section:
                payload = dict(payload, section=section)
        matched = [
            wanted for wanted in requested_sections if section_matches(section, wanted)
        ]
        topical = topic_hits(intent, payload.get("text"))
        if topical:
            matched.extend(topical)
        if not matched:
            continue
        explicit_matches = [
            wanted for wanted in explicit_sections if section_matches(section, wanted)
        ]
        content = payload.get("text", "")
        terms = set(intent.metrics) | set(intent.concepts) | set(intent.derived_metrics)
        matched_terms = terms & {item.canonical for item in match_terms(content)}
        explanation_terms = (
            sum(
                token in content
                for token in ("原因", "驱动", "价格", "销量", "成本", "影响", "风险")
            )
            if intent.explain
            else 0
        )
        score = min(
            0.02 * len(matched)
            + 0.08 * len(matched_terms)
            + 0.01 * explanation_terms
            + 0.3 * bool(explicit_matches) + 0.24 * len(topical),
            0.8,
        )
        candidates.append(
            (
                str(row.id),
                {
                    "score": score,
                    "metadata": payload,
                    "retrieval_path": "semantic",
                    "topic_hits": topical,
                    "section_match": matched,
                    "explicit_section_match": explicit_matches,
                    "section_terms": sorted(matched_terms),
                },
            )
        )
    candidates.sort(
        key=lambda item: (
            -item[1]["score"],
            -len(item[1]["explicit_section_match"]),
            -len(item[1]["section_match"]),
            int(item[1]["metadata"].get("page_num") or 0),
            item[0],
        )
    )
    section_reserved = []
    for wanted in intent.sections:
        match = next(
            (item for item in candidates if wanted in item[1]["section_match"]), None
        )
        if match and all(match[0] != item[0] for item in section_reserved):
            section_reserved.append(match)
    selected_ids = {item[0] for item in section_reserved}
    return [
        *section_reserved,
        *(item for item in candidates if item[0] not in selected_ids),
    ][:limit]


def explicit_section_titles(query):
    """Extract a subsection named by the question, such as ``六、可能面对的风险``."""
    titles = []
    numbered = re.findall(
        r"(?:第[一二三四五六七八九十0-9]+节)?\s*[（(]?[一二三四五六七八九十0-9]+[、.．)）]\s*([^，,。？！?；;]+)",
        query,
    )
    for candidate in numbered:
        title = re.split(
            r"披露|说明|解释|列示|包含|包括|有哪些|是什么|如何|情况|内容|经营风险",
            candidate,
            maxsplit=1,
        )[0].strip(" ：:、，,。. ")
        if 2 <= len(title) <= 32:
            titles.append(title)
    return tuple(dict.fromkeys(titles))


def apply_financial_constraints(query, docs, intent=None):
    """Apply hard entity/year constraints and transparent finance-aware boosts."""
    intent = intent or parse_query_intent(query)
    ranked = []
    requested = set(intent.metrics) | set(intent.concepts) | set(intent.derived_metrics)
    for key, raw_info in docs:
        info = dict(raw_info)
        metadata = info.get("metadata") or {}
        company = metadata.get("company")
        year = metadata.get("year")
        section = metadata.get("section", "")
        if intent.companies and company not in intent.companies:
            continue
        if intent.years:
            try:
                year = int(year)
            except (TypeError, ValueError):
                continue
            if year not in intent.years:
                continue
        scope = metadata.get("scope")
        if intent.scope and scope and scope != intent.scope:
            continue
        if (
            intent.scope
            and section.startswith(("母公司", "合并"))
            and not section.startswith(intent.scope)
        ):
            continue
        if (
            intent.explain
            and intent.sections
            and not info.get("exact")
            and metadata.get("type") != "facts"
            and section
            and not info.get("topic_hits")
            and not section.startswith("Markdown 字符")
            and not any(section_matches(section, wanted) for wanted in intent.sections)
        ):
            continue

        content = metadata.get("text", "")
        if (
            "风险因素" in intent.sections
            and not info.get("exact")
            and not re.search("审计|错报|信用减值", query)
            and re.search("重大错报|审计风险|信用风险特征组合|预期信用损失", content)
        ):
            continue
        found_terms = {match.canonical for match in match_terms(content)}
        score = float(info.get("rerank_score", info.get("score", 0.0)) or 0.0)
        bonus = 0.0
        reasons = []
        if intent.companies and company in intent.companies:
            bonus += 0.12
            reasons.append("company")
        if intent.years and year in intent.years:
            bonus += 0.12
            reasons.append("year")
        matched = requested & found_terms
        if matched:
            bonus += min(0.16, 0.06 * len(matched))
            reasons.append("metric_or_concept")
        evidence_type = (
            "fact"
            if info.get("exact") or metadata.get("type") == "facts"
            else "passage"
        )
        if evidence_type in intent.evidence_types:
            bonus += 0.06 if intent.explain == (evidence_type == "passage") else 0.02
            reasons.append("evidence_type")
        if "note" in intent.evidence_types and "附注" in section:
            bonus += 0.03
            reasons.append("note_evidence")
        if intent.sections and any(
            section_matches(section, wanted) for wanted in intent.sections
        ):
            bonus += 0.06
            reasons.append("section")
        if intent.scope and (scope == intent.scope or section.startswith(intent.scope)):
            bonus += 0.08
            reasons.append("scope")
        info["constraint_bonus"] = bonus
        info["constraint_reasons"] = reasons
        info["rerank_score"] = score + bonus
        ranked.append((key, info))
    return sorted(
        ranked,
        key=lambda item: item[1].get("rerank_score", 0.0),
        reverse=True,
    )


SECTION_ALIASES = {
    "风险因素": ("风险因素", "可能面对的风险", "重大风险提示", "风险挑战", "风险"),
    "管理层讨论与分析": (
        "管理层讨论与分析",
        "经营情况讨论与分析",
        "经营情况的讨论与分析",
    ),
    "主营业务分析": ("主营业务分析", "主要业绩驱动因素", "报告期内公司从事的业务情况"),
    "分产品经营情况": ("分产品", "主要产品", "产品产量", "产品价格"),
    "财务报表附注": ("附注", "财务报表项目注释"),
    "财务报表": ("资产负债表", "利润表", "现金流量表", "财务报表"),
    "现金流": ("现金流", "现金流量表"),
}


def operational_risk(metadata):
    """Distinguish business risk disclosures from audit and accounting boilerplate."""
    section = metadata.get("section") or ""
    return bool(
        re.search(
            r"可能面[临对]的风险|经营风险|风险因素|业务风险|原材料价格波动的?风险"
            r"|宏观经济波动风险|环保和安全风险|主要风险及应对|波动的?风险|汇率风险",
            section,
        )
    )


def section_matches(section, wanted):
    """Match an intent section to the report's actual chapter heading vocabulary."""
    if not section:
        return False
    aliases = SECTION_ALIASES.get(wanted, (wanted,))
    return any(alias in section or section in alias for alias in aliases)


def select_period_diverse(docs, years, limit=5):
    """Reserve one evidence item per requested year before filling by rank."""
    if len(years) < 2:
        return docs[:limit]
    chosen = []
    used = set()
    for year in years:
        item = next(
            (
                (key, info)
                for key, info in docs
                if info.get("metadata", {}).get("year") == year and key not in used
            ),
            None,
        )
        if item:
            chosen.append(item)
            used.add(item[0])
    chosen.extend((key, info) for key, info in docs if key not in used)
    return chosen[:limit]


def select_intent_diverse(docs, intent, limit=5):
    """Reserve evidence for every explicitly requested company/year pair."""
    if len(intent.companies) < 2 and len(intent.years) < 2:
        return docs[:limit]
    companies = intent.companies or (None,)
    years = intent.years or (None,)
    chosen = []
    used = set()
    for company in companies:
        for year in years:
            item = next(
                (
                    (key, info)
                    for key, info in docs
                    if key not in used
                    and (
                        company is None
                        or info.get("metadata", {}).get("company") == company
                    )
                    and (year is None or info.get("metadata", {}).get("year") == year)
                ),
                None,
            )
            if item:
                chosen.append(item)
                used.add(item[0])
    chosen.extend((key, info) for key, info in docs if key not in used)
    return chosen[:limit]


async def apply_mmr(
    query: str, docs, top_k: int = 5, candidate_k: int = 10, lambda_param: float = 0.7
):
    candidates = docs[:candidate_k]
    if len(candidates) <= top_k:
        return candidates

    def _extract_text(info):
        md = info.get("metadata", {}) if isinstance(info, dict) else {}
        return md.get("text") or md.get("content") or md.get("content_ltks") or ""

    texts = [_extract_text(info) for _, info in candidates]
    if not any(t.strip() for t in texts):
        return candidates[:top_k]

    def _embed():
        q_emb = next(dense_model.query_embed(query)).tolist()
        d_embs = [e.tolist() for e in dense_model.embed(texts)]
        return q_emb, d_embs

    try:
        q_emb, d_embs = await asyncio.to_thread(_embed)
        selected = mmr(
            q_emb, d_embs, candidates, lambda_param=lambda_param, top_k=top_k
        )
        return selected
    except Exception:
        return candidates[:top_k]


def rerank_candidates(query, docs, intent=None):
    """Shared cross-encoder and deterministic finance constraint reranking."""
    intent = intent or parse_query_intent(query)
    return apply_financial_constraints(query, Reranker().rerank(query, docs), intent)


async def diversify_candidates(query, ranked, candidates, intent=None):
    """Shared MMR, entity/period coverage, and verified-cell preservation."""
    intent = intent or parse_query_intent(query)
    count = 10 if len(intent.years) > 1 or len(intent.companies) > 1 else 5
    coverage_count = (
        len(intent.companies or (None,)) * len(intent.years or (None,))
        if len(intent.companies) > 1 or len(intent.years) > 1
        else 0
    )
    reserved = (
        select_intent_diverse(ranked, intent, coverage_count) if coverage_count else []
    )
    section_reserved = []
    covered = set()
    for item in ranked:
        info = item[1]
        keys = {(info["metadata"].get("company"), t) for t in info.get("topic_hits", [])}
        if keys - covered:
            section_reserved.append(item)
            covered.update(keys)
    if "风险因素" in intent.sections:
        for company in intent.companies or (None,):
            relevant = [
                item
                for item in ranked
                if operational_risk(item[1].get("metadata", {}))
                and (not company or item[1]["metadata"].get("company") == company)
            ]
            section_reserved.extend(relevant[:2])
    for wanted in intent.sections:
        match = next(
            (
                item
                for item in ranked
                if wanted in item[1].get("section_match", ())
                or wanted in item[1].get("explicit_section_match", ())
            ),
            None,
        )
        if match and all(match[0] != item[0] for item in section_reserved):
            section_reserved.append(match)
    if settings.ENABLE_MMR:
        selected = await apply_mmr(
            query,
            ranked,
            top_k=count,
            candidate_k=20,
            lambda_param=settings.MMR_LAMBDA,
        )
    else:
        selected = ranked[:count]
    selected = select_period_diverse(selected, intent.years, count)
    pool = []
    seen = set()
    for item in [*section_reserved, *reserved, *selected, *ranked]:
        if item[0] not in seen:
            pool.append(item)
            seen.add(item[0])
    selected = select_intent_diverse(pool, intent, count)
    return pin(candidates, selected, count)


def include_calculation_sources(selected):
    """Include each distinct report point used by a verified calculation as a source."""
    expanded = list(selected)
    seen = {str(key) for key, _ in selected}
    for _, info in selected:
        if not info.get("exact"):
            continue
        metadata = info.get("metadata") or {}
        for cell in metadata.get("cells", []):
            key = str(cell.get("evidence_id") or "")
            fact = cell.get("fact") or {}
            if not key or key in seen or not fact:
                continue
            seen.add(key)
            point_id = int(key) if key.isdigit() else key
            expanded.append(
                (
                    point_id,
                    {
                        "exact": True,
                        "score": info.get("score", 1.0),
                        "retrieval_path": "structured",
                        "metadata": {
                            "company": cell.get("company"),
                            "year": cell.get("report_year"),
                            "section": cell.get("section"),
                            "source": cell.get("source"),
                            "page_num": cell.get("page_num"),
                            "scope": cell.get("scope"),
                            "metric": cell.get("metric"),
                            "fact": fact,
                            "text": (
                                f"{cell.get('company')} {cell.get('section')} {cell.get('metric')} "
                                f"{fact.get('period')} {fact.get('raw')} {fact.get('unit')}"
                            ),
                        },
                    },
                )
            )
    return expanded


def coverage_gaps(intent, docs):
    """A matching company alone cannot substantiate an explanation."""
    if intent.retrieval_mode == "structured":
        return []
    gaps = []
    if re.search(r"(?<!净)(?<!营业)(?<!毛)(?<!总)利润(?:变化|增长|下降|变动)", intent.query):
        gaps.append("利润口径未明确，请区分净利润、营业利润或利润总额")
    for company in intent.companies or (None,):
        for year in intent.years or (None,):
            passages = [
                row.payload
                for row in docs
                if not row.payload.get("selected_fact")
                and row.payload.get("type") in ("text", "mdna")
                and (not company or row.payload.get("company") == company)
                and (not year or str(row.payload.get("year")) == str(year))
            ]
            label = f"{company or ''}{year or ''}"
            if not passages:
                gaps.append(f"{label}缺少相关原文")
                continue
            for concept, pattern in (
                ("盈利能力", "盈利能力|净利润|利润率|净资产收益率"),
                ("有息负债", "有息负债|有息债务|借款|债券"),
                ("偿债能力", "偿债|流动性风险|到期债务"),
            ):
                if concept in intent.concepts and not any(
                    re.search(pattern, item.get("text") or "") for item in passages
                ):
                    gaps.append(f"{label}缺少{concept}相关披露")
            if "风险因素" in intent.sections and "风险" in intent.query and not any(
                operational_risk(item) for item in passages
            ):
                gaps.append(f"{label}未定位经营风险章节")
            if re.search("原因|为什么|驱动|为何", intent.query):
                for metric in intent.metrics or ("",):
                    if not any(
                        (not metric or metric in (item.get("text") or ""))
                        and re.search(
                            "由于|主要系|主要是|导致|受.+影响|所致|原因[为是]|变动原因说明",
                            item.get("text") or "",
                        )
                        for item in passages
                    ):
                        gaps.append(f"{label}{metric}缺少明确的原因披露")
    return gaps


def restatement_source(company, year, periods):
    condition = qmodels.Filter(must=[
        qmodels.FieldCondition(key=k, match=qmodels.MatchValue(value=v))
        for k, v in (("company", company), ("year", year), ("type", "text"))
    ])
    offset = None
    while True:
        rows, offset = client.scroll(
            COLLECTION_NAME, scroll_filter=condition, offset=offset,
            limit=256, with_payload=QDRANT_PAYLOAD_FIELDS,
        )
        for row in rows:
            text = row.payload.get("text", "")
            if adjustment_reason(text) and any(p[:4] in text for p in periods):
                return row
        if offset is None:
            return None


async def hydrate_evidence(query, selected, intent=None):
    """Load full selected payloads and expose one normalized evidence projection."""
    intent = intent or parse_query_intent(query)
    source_selection = include_calculation_sources(selected)
    ids = [doc_id for doc_id, _ in source_selection]
    rows = await asyncio.to_thread(
        client.retrieve, collection_name=COLLECTION_NAME, ids=ids
    )
    by_id = {row.id: row for row in rows}
    if not ids or any(key not in by_id for key in ids):
        raise ValueError("Missing retrieval evidence")
    docs = focus([by_id[key] for key in ids], source_selection)
    for row in docs:
        section = by_id[row.id].payload.get("section") or ""
        if section.startswith("Markdown 字符"):
            headings = re.findall(
                r"(?m)^#{1,6}\s+([^\n]{1,90})", row.payload.get("text", "")
            )
            if headings:
                row.payload = dict(row.payload, section=" > ".join(headings))
    for key, info in selected:
        metadata = info.get("metadata", {})
        prefix = metadata.get("row_prefix")
        if prefix and metadata.get("text") == prefix + by_id[key].payload.get("text", ""):
            by_id[key].payload = dict(
                by_id[key].payload, text=metadata["text"],
                prefix_source_id=metadata["prefix_source_id"],
            )
    adjustments = {}
    for _, info in selected:
        md = info.get("metadata", {})
        for cell in md.get("cells", []) or [{"fact": md.get("fact") or {}}]:
            fact = cell["fact"]
            if fact.get("variant") and md.get("company"):
                year = cell.get("report_year") or md.get("report_year") or md.get("year")
                adjustments.setdefault((md["company"], year), set()).add(fact["period"])
    for (company, year), periods in adjustments.items():
        row = await asyncio.to_thread(restatement_source, company, year, periods)
        if row and row.id not in by_id:
            docs.append(row)
            by_id[row.id] = row
    cards = build_evidence_cards(source_selection, docs)
    evidence = response_evidence(cards)
    gaps = coverage_gaps(intent, docs)
    requirements = []
    for company in intent.companies:
        for year in intent.years:
            for metric in (*intent.metrics, *intent.derived_metrics):
                evidence_ids = []
                for card in cards:
                    if card.company != company or card.verification_status != "exact":
                        continue
                    if (card.metric or "").split("(")[0] != metric:
                        continue
                    inputs = (card.calculation or {}).get("inputs", [])
                    periods = [card.period, *(v.get("period") for v in inputs)]
                    if any(str(period).startswith(str(year)) for period in periods):
                        evidence_ids.append(card.evidence_id)
                requirements.append(dict(
                    company=company, period=year, metric=metric,
                    evidence_ids=evidence_ids, satisfied=bool(evidence_ids),
                ))
    missing = [*intent.missing, *gaps]
    aligned_conflicts = []
    for _, info in selected:
        if info.get("exact"):
            missing.extend(info.get("metadata", {}).get("pending", []))
            aligned_conflicts.extend(info.get("metadata", {}).get("conflicts", []))
    conflicts = [*evidence["conflicts"], *aligned_conflicts]
    unique_conflicts = []
    seen_conflicts = set()
    for conflict in conflicts:
        identity = repr(conflict)
        if identity not in seen_conflicts:
            seen_conflicts.add(identity)
            unique_conflicts.append(conflict)
    evidence["conflicts"] = unique_conflicts
    paths = {
        info.get("retrieval_path")
        for _, info in selected
        if info.get("retrieval_path") in ("structured", "semantic")
    }
    if not paths:
        exact = any(info.get("exact") for _, info in selected)
        passages = any(not info.get("exact") for _, info in selected)
        paths = ({"structured"} if exact else set()) | (
            {"semantic"} if passages else set()
        )
    mode = (
        "hybrid"
        if {"structured", "semantic"} <= paths
        else "structured"
        if "structured" in paths
        else "semantic"
        if "semantic" in paths
        else intent.retrieval_mode
    )
    sources = []
    for row in docs:
        payload = getattr(row, "payload", {}) or {}
        sources.append(
            {
                "id": str(getattr(row, "id", "")),
                "doc_id": payload.get("doc_id", ""),
                "title": payload.get("title", ""),
                "source": payload.get("source", ""),
                "year": payload.get("year"),
                "page_num": payload.get("page_num"),
                "section": payload.get("section"),
                "company": payload.get("company", ""),
                "selected_fact": payload.get("selected_fact"),
                "computed": payload.get("computed") or [],
                "pdf_file": payload.get("pdf_file"),
            }
        )
    fact_status = evidence_status(query, selected)
    status = fact_status
    notice = evidence_notice(query, selected)
    requirement = evidence_requirement(query, selected)
    if intent.retrieval_mode == "hybrid":
        requirement = requirement or (
            "仅使用已核验单元格的数值。解释须引用原文，不能从金额变化推断披露原因。"
        )
        if not evidence["verified_facts"] and not evidence["calculations"]:
            status = "unverified"
            missing.append("缺少已核验的财务证据")
        elif missing or unique_conflicts:
            status = "partial"
    if intent.retrieval_mode == "hybrid" and any(not r["satisfied"] for r in requirements):
        for req in requirements:
            if not req["satisfied"]:
                missing.append(f"{req['company']}{req['period']}年{req['metric']}未核验")
        if status == "exact":
            status = "partial"
    if intent.retrieval_mode == "semantic" and gaps:
        requirement = "只引用有证据的披露，明确未找到的部分，不得推测缺失内容。"
    if gaps and status == "exact":
        status = "partial"
    if gaps or (status != fact_status and missing):
        notice = (notice + " " if notice else "") + "【证据不足】" + "；".join(missing)
        requirement = notice + "\n" + requirement
    return {
        "docs": docs,
        "fact_status": fact_status,
        "passage_coverage": "incomplete"
        if gaps
        else (
            "not_requested" if intent.retrieval_mode == "structured" else "retrieved"
        ),
        "sources": sources,
        "evidence_status": status,
        "notice": notice,
        "requirement": requirement,
        "retrieval_mode": mode,
        "evidence_needs": {
            "requirements": requirements,
            "passages": [card.evidence_id for card in cards
                         if card.evidence_type == "passage"],
            "satisfied": [card.evidence_id for card in cards
                          if card.verification_status == "exact"],
            "unmet": list(dict.fromkeys(missing)),
            "issues": list(dict.fromkeys(
                (["query_understanding"] if intent.missing or intent.ambiguity else [])
                + (["conflict"] if unique_conflicts else [])
                + (["coverage"] if gaps else [])
                + (["unverified"] if status == "unverified" else [])
            )),
        },
        "missing_evidence": list(dict.fromkeys(missing)),
        **evidence,
    }


# ==================== 主 Pipeline v2 ====================
async def rag_quant_pipeline(
    query: str,
    streaming: bool = False,
    memory_context: Dict[str, Any] = None,
):
    """
    RAG + Quant 融合主流程 v2

    Args:
        query: 用户问题
        streaming: 是否流式输出
        memory_context: 记忆上下文（可选，用于 PromptBuilder）

    Returns:
        包含答案、量化信号、来源的结果
    """
    tracer = Tracer()

    # 1. 意图识别
    query_intent = parse_query_intent(query)
    intent = classify_intent(query)

    # 2. 检索 + 重排 + MMR
    tracer.start("retrieval")
    candidate_docs = await smart_retrieval(query, limit=20)
    reranked_docs = await asyncio.to_thread(
        rerank_candidates, query, candidate_docs, query_intent
    )
    final_docs = await diversify_candidates(
        query, reranked_docs, candidate_docs, query_intent
    )

    tracer.end("retrieval")

    # 3. Hydrate the same evidence projection used by Workflow.
    prepared = await hydrate_evidence(query, final_docs, query_intent)
    docs = prepared["docs"]
    status = prepared["evidence_status"]
    notice = prepared["notice"]
    requirement = prepared["requirement"]

    # 4. 量化工具调用
    from app.quant.quant_tool import run_quant_tool

    quant_result = None
    if any(info.get("exact") for _, info in final_docs):
        intent = "rag"
    elif status in ("unverified", "partial"):
        # A fact question whose figures did not all pass takes none from another source.
        pass
    elif intent in ["quant", "hybrid"] or any(
        k in query for k in ["股票", "化工", "买", "卖", "预测"]
    ):
        quant_result = run_quant_tool(query)

    # 5. LLM 生成（使用 PromptBuilder + ContextManager）
    # Nor from memory: an earlier answer may hold a figure that was never verified.
    memory = None if requirement else memory_context
    if streaming:
        response_stream = await generate_answer_stream(
            query,
            docs,
            quant_result,
            memory_context=memory,
            requirement=requirement,
        )
        if notice:
            # Nothing verified, or only part of the question: say so first.
            return leading(notice, response_stream)
        return response_stream
    else:
        answer = await generate_answer(
            query,
            docs,
            quant_result,
            memory_context=memory,
            requirement=requirement,
        )
        answer = add_citation(answer, docs)
        if notice:
            answer = notice + "\n\n" + answer

        return {
            "answer": answer,
            "evidence_status": status,
            "fact_status": prepared["fact_status"],
            "passage_coverage": prepared["passage_coverage"],
            "intent": intent,
            "query_intent": query_intent.to_dict(),
            "retrieval_mode": prepared["retrieval_mode"],
            "evidence_cards": prepared["evidence_cards"],
            "verified_facts": prepared["verified_facts"],
            "semantic_evidence": prepared["semantic_evidence"],
            "calculations": prepared["calculations"],
            "conflicts": prepared["conflicts"],
            "evidence_needs": prepared["evidence_needs"],
            "missing_evidence": prepared["missing_evidence"],
            "quant": quant_result,
            "sources": prepared["sources"],
            "trace": tracer.report()
        }


async def leading(text, stream):
    """Send a notice before the first generated token, then pass the stream through."""
    yield text
    async for chunk in stream:
        yield chunk
