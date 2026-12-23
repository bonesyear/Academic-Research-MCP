"""Pure deterministic hybrid-routing policy for the academic gateway.

This module plans; it never executes searches and never makes upstream calls.
It uses only the Python standard library. The Agent reviews the plan, resolves
real tool names from live list_tools, executes, and judges relevance.
"""

import hashlib
import json
import re
from datetime import date

SCHEMA_VERSION = "1.0"
POLICY_VERSION = "2026-11-18.4"

INTENTS = (
    "doi_metadata",
    "topic_discovery",
    "latest_research",
    "biomedical_evidence",
    "citations",
    "dataset_discovery",
    "open_fulltext",
    "official_web_plus_papers",
)
RESOURCE_TYPES = ("auto", "paper", "preprint", "dataset", "official_web")
PAID_WEB_BACKENDS = ("tavily", "serper")
HARD_MAX_BACKENDS = 3

# Server-bound total-call budget per intent (taskbook §4.2). max_calls is computed
# here from intent/subgoals only; it is NEVER an academic_route input parameter and
# cannot be set or reset by the Agent. Combined intents take the single sufficient
# intent budget, not a sum of subgoal caps (DOI+OA stays 2, not 1+3).
INTENT_MAX_CALLS = {
    "doi_metadata": 1,            # DOI metadata only; DOI+OA raised to 2 below
    "topic_discovery": 3,
    "latest_research": 6,
    "biomedical_evidence": 5,
    "citations": 3,               # normal bidirectional; high-citation pressure -> 4
    "dataset_discovery": 4,
    "open_fulltext": 3,
    "official_web_plus_papers": 3,
}


def _max_calls(intent, f):
    """Server-side total-call budget. DOI+OA is exactly 2; high-citation pressure 4."""
    if intent == "doi_metadata":
        return 2 if f["oa_fulltext"] else 1
    if intent == "citations":
        return 4 if f["high_citation"] else 3
    return INTENT_MAX_CALLS[intent]


def _intent_backend_cap(intent, f):
    """Intent-level hard cap on distinct backends (taskbook §4.3).

    Prevents the Agent silently widening a standard route by requesting a larger
    max_backends. Requests above the cap are clamped (budget_clamped), and because
    the effective max_backends feeds the deterministic plan_id, an inflated request
    collapses to the same plan_id and cannot reset the call budget by re-planning.
    """
    if intent == "doi_metadata":
        return 2
    if intent == "dataset_discovery":
        return 2
    if intent == "citations" and f["high_citation"]:
        return 2
    return HARD_MAX_BACKENDS

ROUTE_INPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "question": {"type": "string", "description": "Natural-language academic question (required)."},
        "subject": {"type": "string", "default": "auto", "description": "auto or a discipline hint (e.g. cs, medicine)."},
        "from_date": {"type": "string", "description": "Optional YYYY-MM-DD lower bound."},
        "to_date": {"type": "string", "description": "Optional YYYY-MM-DD upper bound."},
        "needs_fulltext": {"type": "boolean", "default": False},
        "resource_type": {"type": "string", "enum": list(RESOURCE_TYPES), "default": "auto"},
        "max_backends": {"type": "integer", "minimum": 1, "maximum": 3, "default": 2},
        "allow_paid_web": {"type": "boolean", "default": True, "description": "Allow free-tier web engines (Tavily/Serper) for genuine official-web needs. Default true; set false to exclude them. Free tiers are rate-limited; never auto-retry."},
    },
    "required": ["question"],
    "additionalProperties": False,
}

# --- keyword catalog (lowercased substring matching; EN + ZH) ---
LATEST_KW = ["最新", "近期", "近一年", "最近", "新进展", "今年", "去年", "预印本",
             "latest", "recent", "state of the art", "sota", "preprint", "new advances"]
BIOMED_KW = ["pubmed", "临床", "随机对照", "rct", "系统综述", "meta分析", "meta-analysis",
             "荟萃", "药物", "患者", "生物医学", "疗效", "安全性", "队列", "cohort",
             "biomedical", "clinical", "trial", "glp-1", "糖尿病", "mace"]
BIOMED_SUBJECTS = {"medicine", "medical", "biology", "biomedical", "clinical", "医学", "生物", "生物医学", "临床"}
CITATION_KW = ["被引", "引用", "引文", "citations", "cited by", "citing", "citation", "被引文献", "施引"]
REFERENCE_KW = ["参考文献", "references", "reference list", "参考书目", "引用的文献"]
DATASET_KW = ["数据集", "dataset", "data set", "观测数据", "datacite",
              "数据仓库", "数据存储库", "data repository"]
OA_KW = ["开放获取", "全文", "open access", "fulltext", "full text", "合法全文", "oa", "pdf",
         "开放版本", "legal oa", "open fulltext"]
OFFICIAL_KW = ["官方", "官网", "政策", "指导", "指南", "机构资料", "政府", "official", "guideline",
               "policy", "unesco", "government", "官方指导"]
CS_KW = ["计算机科学", "人工智能", "机器学习", "深度学习", "rag", "retrieval augmented",
         "retrieval-augmented", "llm", "大模型", "transformer", "arxiv", "computer science",
         "artificial intelligence", "machine learning", "deep learning", "nlp"]
CS_SUBJECTS = {"cs", "computer science", "ai", "artificial intelligence", "计算机", "人工智能", "ml"}
CHINA_KW = ["中国", "中文", "国内", "小学", "中学", "学段", "china", "chinese", "cnki", "万方"]
HIGH_CITATION_KW = ["高引", "高被引", "著名", "经典", "attention is all you need", "transformer",
                    "highly cited", "high citation", "seminal", "压力", "大量引用"]
FIND_PAPER_KW = ["找论文", "寻找论文", "检索论文", "找几篇", "找一些", "篇论文", "论文并",
                 "find papers", "search papers", "find paper", "查找论文"]


def _has(text, keywords):
    return any(k in text for k in keywords)


def _has_chinese(text):
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


DOI_RE = re.compile(r"10\.\d{4,9}/[^\s\"'<>]+", re.I)


def _extract_doi(text):
    m = DOI_RE.search(text)
    if not m:
        return None
    return m.group(0).rstrip(".,;:)]}").lower()


def _item(backend, capability, reason, when, limits):
    return {"backend": backend, "capability": capability, "reason": reason, "when": when, "limits": limits}


def _error(message):
    return {"source": "academic_route", "error": message, "error_category": "planning_parameter_error"}


def _validate(question, subject, from_date, to_date, needs_fulltext, resource_type, max_backends, allow_paid_web):
    if not isinstance(question, str) or not question.strip():
        return _error("question is required and must be a non-empty string")
    if not isinstance(subject, str):
        return _error("subject must be a string")
    if resource_type not in RESOURCE_TYPES:
        return _error(f"resource_type must be one of {RESOURCE_TYPES}")
    if not isinstance(max_backends, int) or isinstance(max_backends, bool) or not (1 <= max_backends <= HARD_MAX_BACKENDS):
        return _error("max_backends must be an integer in 1..3")
    if not isinstance(needs_fulltext, bool):
        return _error("needs_fulltext must be a boolean")
    if not isinstance(allow_paid_web, bool):
        return _error("allow_paid_web must be a boolean")
    parsed = {}
    for label, value in (("from_date", from_date), ("to_date", to_date)):
        if value is None or value == "":
            parsed[label] = None
            continue
        if not isinstance(value, str):
            return _error(f"{label} must be a YYYY-MM-DD string")
        try:
            parsed[label] = date.fromisoformat(value)
        except ValueError:
            return _error(f"{label} is not a valid YYYY-MM-DD date: {value!r}")
    if parsed["from_date"] and parsed["to_date"] and parsed["from_date"] > parsed["to_date"]:
        return _error("from_date must be <= to_date")
    return None


def _features(question, subject, resource_type, needs_fulltext, from_date, to_date):
    q = question.lower()
    subj = (subject or "auto").lower()
    doi = _extract_doi(question)
    f = {
        "doi": doi,
        "arxiv_doi": bool(doi and doi.startswith("10.48550/arxiv.")),
        "latest": _has(q, LATEST_KW) or bool(from_date or to_date) or resource_type == "preprint",
        "biomedical": _has(q, BIOMED_KW) or subj in BIOMED_SUBJECTS,
        "citations": _has(q, CITATION_KW),
        "references": _has(q, REFERENCE_KW),
        "dataset": _has(q, DATASET_KW) or resource_type == "dataset",
        "oa_fulltext": _has(q, OA_KW) or bool(needs_fulltext),
        "official_web": _has(q, OFFICIAL_KW) or resource_type == "official_web",
        "cs_ai": _has(q, CS_KW) or subj in CS_SUBJECTS,
        "preprint": resource_type == "preprint" or _has(q, ["预印本", "preprint", "arxiv"]),
        "chinese": _has(q, CHINA_KW),
        "high_citation": _has(q, HIGH_CITATION_KW),
    }
    discovery_default = not (f["doi"] or f["dataset"] or f["oa_fulltext"] or f["citations"]
                             or f["references"] or f["biomedical"] or f["official_web"])
    f["find_papers"] = f["latest"] or _has(q, FIND_PAPER_KW) or discovery_default
    return f


def _intent(f):
    if f["official_web"] and f["find_papers"]:
        return "official_web_plus_papers"
    if f["dataset"]:
        return "dataset_discovery"
    if f["references"] or f["citations"]:
        return "citations"
    if f["biomedical"]:
        return "biomedical_evidence"
    if f["latest"]:
        return "latest_research"
    if f["oa_fulltext"] and not f["doi"]:
        return "open_fulltext"
    if f["doi"]:
        return "doi_metadata"
    if f["official_web"]:
        return "official_web_plus_papers"
    return "topic_discovery"


def _subgoals(f, intent):
    goals = []
    if f["doi"]:
        goals.append({"id": "verify_doi_metadata", "goal": "Verify DOI registration metadata (title/authors/year/venue)."})
    if f["dataset"]:
        goals.append({"id": "discover_datasets", "goal": "Find real Datasets (resourceTypeGeneral=Dataset), excluding papers/data-papers."})
    if f["official_web"]:
        goals.append({"id": "official_web_facts", "goal": "Retrieve official web/policy/institutional facts from official pages."})
    if f["biomedical"]:
        goals.append({"id": "biomedical_evidence", "goal": "Find biomedical evidence with study-type and population constraints."})
    if f["find_papers"]:
        goals.append({"id": "discover_papers", "goal": "Discover relevant papers and verify metadata."})
    if f["references"]:
        goals.append({"id": "expand_references", "goal": "Expand references (what this work cites)."})
    if f["citations"]:
        goals.append({"id": "expand_citations", "goal": "Expand citations (what cites this work)."})
    if f["oa_fulltext"]:
        goals.append({"id": "legal_oa_fulltext", "goal": "Find legal open-access status/location/version/license/fulltext."})
    if not goals:
        goals.append({"id": "discover_papers", "goal": "Conservative topic discovery."})
    for g in goals:
        g["covered"] = True
        g["backends"] = []
        g["note"] = ""
    return goals


def _routes(intent, f, allow_paid_web):
    """Return (primary, fallbacks, avoid) route items per the policy matrix."""
    primary, fallbacks, avoid = [], [], []
    paid_reason = "web engine excluded (allow_paid_web=false); Tavily/Serper offer free tiers, opt-in only"

    if intent == "doi_metadata":
        if f["arxiv_doi"]:
            primary.append(_item("datacite", "doi_metadata",
                                 "arXiv DOI is registered at DataCite; authoritative registration metadata.",
                                 "always for known arXiv/DataCite-registered DOI", "1 DOI lookup"))
            avoid.append({"backend": "crossref", "reason": "arXiv DOI is not in Crossref; a probe would be a meaningless valid_empty."})
        else:
            primary.append(_item("crossref", "work_metadata",
                                 "Crossref is the DOI registration authority for journal metadata.",
                                 "always for DOI verification", "1 work lookup"))
            fallbacks.append(_item("datacite", "doi_metadata",
                                   "DataCite holds DOIs registered there (e.g. arXiv, datasets).",
                                   "Crossref valid_empty, known DataCite DOI, or Crossref unavailable", "1 DOI lookup"))
        if f["oa_fulltext"]:
            primary.append(_item("unpaywall", "legal_oa",
                                 "Unpaywall reports legal OA status/location/version/license.",
                                 "after metadata verification, for OA/fulltext need", "1 DOI lookup"))
            fallbacks.append(_item("europepmc", "fulltext",
                                   "Europe PMC provides legal biomedical fulltext.",
                                   "biomedical fulltext needed and Unpaywall insufficient", "1 fulltext fetch"))
            fallbacks.append(_item("core", "search_or_output",
                                   "CORE supplementary legal-OA search/output (free API key).",
                                   "Unpaywall insufficient and a non-biomedical OA fulltext gap remains; bounded fallback only",
                                   "limited results; DOI+OA total still capped at max_calls=2"))

    elif intent == "open_fulltext":
        primary.append(_item("unpaywall", "legal_oa",
                             "Unpaywall is the primary legal-OA resolver.",
                             "always for OA/fulltext need", "1 DOI lookup"))
        fallbacks.append(_item("europepmc", "fulltext",
                               "Europe PMC legal biomedical fulltext.",
                               "biomedical fulltext needed", "1 fulltext fetch"))
        fallbacks.append(_item("core", "search_or_output",
                               "CORE supplementary legal-OA search/output (free API key).",
                               "Unpaywall insufficient and not biomedical; bounded fallback", "limited results"))

    elif intent == "topic_discovery":
        primary.append(_item("semantic-scholar", "paper_search",
                             "Semantic Scholar gives relevant paper search with metadata.",
                             "always for broad topic discovery", "<=10 results, summary fields"))
        fallbacks.append(_item("openalex", "paper_search",
                               "OpenAlex adds structured metadata, citation counts, institutions.",
                               "structured metadata/citation counts/institutions needed", "precise filter + sort + detail=summary"))
        fallbacks.append(_item("openaire", "coverage_supplement",
                               "OpenAIRE supplements coverage (e.g. regional/EU outputs).",
                               "coverage gap after primary", "limited results"))

    elif intent == "latest_research":
        if f["biomedical"]:
            primary.append(_item("pubmed", "biomedical_search",
                                 "PubMed indexes latest biomedical literature with study-type filters.",
                                 "latest biomedical research", "date window + study-type filters"))
            fallbacks.append(_item("europepmc", "biomedical_search",
                                   "Europe PMC supplements biomedical coverage and fulltext.",
                                   "coverage/fulltext supplement", "date window"))
        elif f["cs_ai"] or f["arxiv_doi"] or f["preprint"]:
            primary.append(_item("arxiv", "preprint_search",
                                 "arXiv is primary for CS/AI/preprint latest research.",
                                 "latest CS/AI/preprint research", "explicit submittedDate window + sort, then title/abstract filter"))
            fallbacks.append(_item("semantic-scholar", "paper_search",
                                   "Semantic Scholar supplements formal publication and relevance.",
                                   "formal-publication status or relevance cross-check", "<=10 results"))
            fallbacks.append(_item("openalex", "paper_search",
                                   "OpenAlex supplements with valid from/to + title.search syntax.",
                                   "structured metadata or title-precise topic needed", "from_publication_date/to_publication_date + title.search + detail=summary"))
        else:
            primary.append(_item("semantic-scholar", "paper_search",
                                 "Semantic Scholar is the conservative primary for latest research in other disciplines.",
                                 "latest research outside CS/AI/preprints and biomedicine", "explicit date window where supported + date sorting"))
            fallbacks.append(_item("openalex", "paper_search",
                                   "OpenAlex supplements other disciplines with valid date filters and summary output.",
                                   "structured metadata or coverage supplement", "from_publication_date/to_publication_date + title.search + detail=summary"))

    elif intent == "biomedical_evidence":
        primary.append(_item("pubmed", "biomedical_search",
                             "PubMed supports discipline terms, study-type and population constraints.",
                             "always for biomedical evidence", "study-type + population filters"))
        fallbacks.append(_item("europepmc", "fulltext",
                               "Europe PMC supplements and provides legal fulltext.",
                               "supplement or legal fulltext needed", "1 fulltext fetch"))
        if f["doi"]:
            fallbacks.append(_item("crossref", "work_metadata",
                                   "Crossref only for DOI metadata verification.",
                                   "DOI verification subgoal", "1 work lookup"))

    elif intent == "citations":
        if f["high_citation"]:
            primary.append(_item("openalex", "citations_count",
                                 "OpenAlex provides aggregate citation counts without large payloads.",
                                 "high-citation / large-payload risk", "count + small summary list"))
            primary.append(_item("semantic-scholar", "citations",
                                 "Semantic Scholar provides paginated citation lists.",
                                 "high-citation pressure; paginated lists", "limit=5 page, not full list"))
            fallbacks.append(_item("opencitations", "citations",
                                   "OpenCitations citation lists (open/free).",
                                   "cross-check or OpenAlex/S2 insufficient; bounded small page only",
                                   "limit=5 page; NEVER full high-citation list (IncompleteRead/large-payload risk)"))
            if f["arxiv_doi"]:
                avoid.append({"backend": "crossref", "reason": "arXiv DOI not in Crossref; avoid known valid_empty probe."})
                fallbacks.append(_item("datacite", "doi_metadata",
                                       "DataCite registration metadata + citation count for arXiv DOI.",
                                       "registration metadata needed", "1 DOI lookup"))
        else:
            primary.append(_item("opencitations", "citations",
                                 "OpenCitations is suitable for small/medium citation payloads.",
                                 "small/medium payload references/citations", "limit=5; limit != total"))
            fallbacks.append(_item("semantic-scholar", "citations",
                                   "Semantic Scholar supplements/cross-checks citations.",
                                   "cross-check or OpenCitations unavailable", "limit=5 page"))
            fallbacks.append(_item("openalex", "citations_count",
                                   "OpenAlex supplements counts and lists.",
                                   "count cross-check", "count + small list"))
        if f["find_papers"]:
            # consolidate discovery into semantic-scholar to avoid extra backend
            if not any(p["backend"] == "semantic-scholar" for p in primary):
                primary.append(_item("semantic-scholar", "paper_search",
                                     "Semantic Scholar also verifies the seed paper metadata.",
                                     "paper discovery/verification subgoal", "<=10 results"))

    elif intent == "dataset_discovery":
        primary.append(_item("datacite", "dataset_search",
                             "DataCite is the primary dataset DOI registry.",
                             "always for dataset discovery", "resourceTypeGeneral=Dataset; verify type"))
        fallbacks.append(_item("openaire", "dataset_search",
                               "OpenAIRE supplements dataset coverage.",
                               "coverage supplement", "product_type=dataset"))
        fallbacks.append(_item("datacite", "doi_metadata",
                               "DataCite DOI detail verifies a selected dataset.",
                               "verify selected dataset DOI", "1 DOI lookup"))

    elif intent == "official_web_plus_papers":
        if allow_paid_web:
            primary.append(_item("tavily", "web_search",
                                 "One free-tier web engine for official/policy pages (allow_paid_web=true).",
                                 "genuine official-web need with free-tier web allowed", "single web source; no auto-retry"))
            avoid.append({"backend": "serper", "reason": "do not use two web engines simultaneously by default."})
        else:
            avoid.append({"backend": "tavily", "reason": paid_reason})
            avoid.append({"backend": "serper", "reason": paid_reason})
        primary.append(_item("semantic-scholar", "paper_search",
                             "Academic claims must return to papers.",
                             "academic evidence path", "<=10 results"))
        fallbacks.append(_item("openalex", "paper_search",
                               "OpenAlex supplements academic evidence.",
                               "coverage supplement", "precise filter + detail=summary"))

    # free-tier web excluded only when allow_paid_web=false
    if not allow_paid_web:
        for b in PAID_WEB_BACKENDS:
            if not any(a["backend"] == b for a in avoid):
                avoid.append({"backend": b, "reason": paid_reason})
        primary = [p for p in primary if p["backend"] not in PAID_WEB_BACKENDS]
        fallbacks = [p for p in fallbacks if p["backend"] not in PAID_WEB_BACKENDS]
    return primary, fallbacks, avoid


_CAP_ALIAS = {"work_metadata": "doi_metadata"}


def _norm_cap(capability):
    return _CAP_ALIAS.get(capability, capability)


def _dedup(primary, fallbacks):
    seen, p = set(), []
    for item in primary:
        if item["backend"] not in seen:
            seen.add(item["backend"])
            p.append(item)
    fseen, f = set(), []
    for item in fallbacks:
        if item["backend"] not in seen and item["backend"] not in fseen:
            fseen.add(item["backend"])
            f.append(item)
    return p, f


def _apply_health(primary, fallbacks, health, assumptions):
    health = health or {}
    readyish = ("ready", "unknown", None)
    new_primary, used_fallbacks = [], []
    for item in primary:
        status = health.get(item["backend"], "unknown")
        if status in readyish:
            new_primary.append(item)
            continue
        repl = None
        for fb in fallbacks:
            if (_norm_cap(fb["capability"]) == _norm_cap(item["capability"])
                    and health.get(fb["backend"], "unknown") in readyish
                    and fb["backend"] not in [p["backend"] for p in new_primary]
                    and fb not in used_fallbacks):
                repl = fb
                break
        if repl is not None:
            used_fallbacks.append(repl)
            promoted = dict(repl)
            promoted["when"] = f"promoted to primary: {item['backend']} is {status} (process state)"
            new_primary.append(promoted)
            assumptions.append(f"Primary backend '{item['backend']}' is {status}; promoted same-capability fallback '{repl['backend']}'.")
        else:
            kept = dict(item)
            kept["when"] = item["when"] + f" [backend process {status}; execution may fail]"
            new_primary.append(kept)
            assumptions.append(f"Primary backend '{item['backend']}' is {status} and no same-capability fallback is ready.")
    new_fallbacks = [fb for fb in fallbacks if fb not in used_fallbacks]
    return new_primary, new_fallbacks


def _assign_subgoals(subgoals, primary, fallbacks, intent, f):
    by_backend = {}
    for item in primary + fallbacks:
        by_backend.setdefault(item["backend"], item)
    order = [p["backend"] for p in primary] + [fb["backend"] for fb in fallbacks]
    seen = []
    for b in order:
        if b not in seen:
            seen.append(b)
    mapping = {
        "verify_doi_metadata": ["datacite", "crossref"] if f["arxiv_doi"] else ["crossref", "datacite"],
        "discover_datasets": ["datacite", "openaire"],
        "official_web_facts": ["tavily", "serper"],
        "biomedical_evidence": ["pubmed", "europepmc"],
        "discover_papers": ["arxiv", "semantic-scholar", "openalex", "pubmed", "openaire"],
        "expand_references": ["opencitations", "semantic-scholar", "openalex"],
        "expand_citations": ["opencitations", "semantic-scholar", "openalex"],
        "legal_oa_fulltext": ["unpaywall", "europepmc", "core"],
    }
    for g in subgoals:
        prefs = mapping.get(g["id"], seen)
        chosen = [b for b in prefs if b in seen]
        if not chosen:
            chosen = seen[:1]
        g["backends"] = chosen
        if g["id"] == "official_web_facts" and not any(b in seen for b in PAID_WEB_BACKENDS):
            g["covered"] = False
            g["note"] = "Official-web path requires a free-tier web engine which is excluded (allow_paid_web=false); not covered within safe budget."
    return subgoals


def _apply_budget(primary, fallbacks, subgoals, max_backends, assumptions):
    distinct = []
    for p in primary:
        if p["backend"] not in distinct:
            distinct.append(p["backend"])
    keep = distinct[:max_backends]
    dropped = distinct[max_backends:]
    if dropped:
        primary = [p for p in primary if p["backend"] in keep]
        assumptions.append(f"max_backends={max_backends} exceeded; dropped backends {dropped}; affected subgoals marked uncovered.")

    # Execution steps may only reference backends that remain primary after budgeting.
    # Fallbacks are alternatives after a real failure, not permission to exceed the budget.
    for g in subgoals:
        original = g["backends"]
        available = [b for b in original if b in keep]
        g["backends"] = available
        if original and not available:
            # `keep` is built from primary only, so a subgoal satisfied purely by fallbacks
            # also lands here with nothing left; that is uncovered too, not just the dropped case.
            g["covered"] = False
            beyond = (f"beyond max_backends={max_backends}" if dropped
                      else f"none of them is primary within max_backends={max_backends}")
            g["note"] = (g["note"] + " ").strip() + f" Not covered: requires backend(s) {original}, {beyond}."

    all_distinct = list(keep)
    for fb in fallbacks:
        if fb["backend"] not in all_distinct:
            all_distinct.append(fb["backend"])
    if len(all_distinct) > HARD_MAX_BACKENDS:
        allowed = all_distinct[:HARD_MAX_BACKENDS]
        fallbacks = [fb for fb in fallbacks if fb["backend"] in allowed]
    return primary, fallbacks, subgoals


def _query_strategy(intent, f, primary, fallbacks, from_date, to_date):
    qs = {}
    backends = {p["backend"] for p in primary + fallbacks}
    window_required = bool(f["latest"]) and not (from_date and to_date)
    if "openalex" in backends:
        qs["openalex"] = {
            "date_filter_syntax": "from_publication_date:YYYY-MM-DD,to_publication_date:YYYY-MM-DD",
            "title_filter": "title.search:<terms> for exact-title topic (default search maps to fulltext.search, NOT title match)",
            "forbidden_syntax": ["until_publication_date", "slash date ranges (publication_date:A/B)"],
            "output": "detail=summary (default); detail=full only when complete records needed",
            "sort": "publication_date:desc for latest; cited_by_count:desc only for citation pressure",
        }
    if "arxiv" in backends:
        qs["arxiv"] = {
            "query": 'all:"<terms>" AND submittedDate:[YYYYMMDDHHMM TO YYYYMMDDHHMM]',
            "sort": "submittedDate desc (date ordering, not citations)",
            "then_filter": "title/abstract relevance; label preprint vs formal acceptance separately",
        }
    if "pubmed" in backends:
        qs["pubmed"] = {"filters": "first pass broad (core topic/drug terms only); add study type (RCT/systematic review/meta-analysis), population, author, journal or date filters only when results are too many or precision is required; if a filtered query returns 0 results, drop filters and retry; do not extrapolate across drugs/populations"}
    if "datacite" in backends:
        qs["datacite"] = {"resourceTypeGeneral": "Dataset", "verify_type": "confirm resourceTypeGeneral=Dataset; exclude paper/data-paper/image/physical object",
                          "keep_fields": ["DOI", "format", "spatial/temporal coverage", "license", "access URL"], "unknown_fields": "mark unknown"}
    if "unpaywall" in backends:
        qs["unpaywall"] = {"record": ["oa_status", "version", "license", "location", "fulltext-vs-abstract basis", "truncation"]}
    if "opencitations" in backends:
        qs["opencitations"] = {"payload_caution": "avoid full high-citation lists", "limit_note": "limit=5 != total 5", "counts": "keep per-source counts/dates separate"}
    if "semantic-scholar" in backends:
        qs["semantic-scholar"] = {"pagination": "use paginated lists; limit=5 is a page not a total", "fields": "title/authors/year/externalIds/citationCount"}
    if "crossref" in backends or "datacite" in backends:
        qs["doi_normalization"] = "normalize DOI (lowercase, strip URL prefix) for dedup; keep PMID/PMCID/arXiv/DataCite/OpenAlex/S2 IDs separately"
    if f["chinese"]:
        qs["regional_coverage"] = {
            "rewrite": "use Chinese + English synonyms",
            "sources": ["openaire", "openalex", "semantic-scholar"],
            "limitation": "no CNKI/Wanfang coverage; must state current sources are insufficient for complete Chinese literature coverage",
            "grading": "population/country/school-stage/empirical-type mismatch cannot be graded R2",
        }
    qs["query_rewrite"] = "preserve original query, rewritten query, and reason"
    qs["window_required"] = window_required
    return qs


def _execution_steps(subgoals, primary, fallbacks):
    caps = {}
    for item in primary + fallbacks:
        caps.setdefault(item["backend"], item["capability"])
    steps = []
    for i, g in enumerate(subgoals, 1):
        backend = g["backends"][0] if g["backends"] else None
        steps.append({
            "step": i,
            "subgoal": g["id"],
            "backend": backend,
            "capability": caps.get(backend),
            "action": g["goal"],
            "covered": g["covered"],
            "when": "execute after Agent resolves real tool name from live list_tools and reviews plan",
            "limits": "respect max_backends and max_calls and stop_conditions; record plan_id",
        })
    return steps


STOP_CONDITIONS = [
    "Default to one primary engine; add a fallback only on failure, insufficient coverage, or explicit cross-check need.",
    "Generally at most two backends; hard cap three; no indiscriminate fan-out even when comparing sources.",
    "Handle network error, rate limit, permission, valid_empty, and low relevance separately.",
    "Never auto-retry metered web services (Tavily/Serper free tiers are rate-limited); bound and justify retries of idempotent free queries.",
    "Stop once evidence satisfies the question's necessary conditions; no purposeless extra calls.",
    "For DOI+OA, stop when Unpaywall fully answers OA status; CORE is only a bounded fallback, never added for 'more sources look better'.",
    "Respect the server-bound max_calls total-call budget; prefer one batch search over per-item detail fan-out. On ROUTE_CALL_BUDGET_EXCEEDED stop and synthesize existing evidence; do not re-plan to expand the budget or bypass via host tools.",
    "empty result is not 'no research'; process ready is not 'upstream query must succeed'.",
]

EVIDENCE_REQUIREMENTS = [
    "title", "authors", "year", "stable ID (DOI/PMID/PMCID/arXiv/DataCite/OpenAlex/S2 kept separately)",
    "backend source", "retrieval date", "content basis (metadata/abstract/fulltext)",
    "relevance grade (R0/R1/R2)", "uncertainty", "dedup before/after counts and version handling",
    "label preprint vs formal version; do not flatten version differences",
    "no 'fulltext verified' claim unless fulltext actually fetched",
]


def _plan_id(payload):
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return "plan_" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def build_plan(question, subject="auto", from_date=None, to_date=None, needs_fulltext=False,
               resource_type="auto", max_backends=2, allow_paid_web=True, backend_health=None):
    """Build a deterministic, auditable retrieval plan. No upstream calls.

    Returns a plan dict on success, or a structured planning_parameter_error dict.
    """
    err = _validate(question, subject, from_date, to_date, needs_fulltext, resource_type, max_backends, allow_paid_web)
    if err:
        return err

    f = _features(question, subject, resource_type, needs_fulltext, from_date, to_date)
    intent = _intent(f)
    subgoals = _subgoals(f, intent)
    primary, fallbacks, avoid = _routes(intent, f, allow_paid_web)
    primary, fallbacks = _dedup(primary, fallbacks)

    assumptions = []
    if f["latest"] and not (from_date and to_date):
        assumptions.append("Time-sensitive question without explicit dates: Agent must supply the actual retrieval date and an explicit window at execution time.")
    if intent == "topic_discovery" and not f["find_papers"]:
        assumptions.append("Intent unclear; using conservative topic discovery.")
    if f["chinese"]:
        assumptions.append("Chinese/regional question: current sources lack CNKI/Wanfang; coverage is incomplete and must be stated.")
    if intent == "official_web_plus_papers" and not allow_paid_web:
        assumptions.append("Official-web subgoal cannot use free-tier web engines (allow_paid_web=false); only the academic-evidence path is executable.")

    primary, fallbacks = _apply_health(primary, fallbacks, backend_health, assumptions)
    primary, fallbacks = _dedup(primary, fallbacks)
    subgoals = _assign_subgoals(subgoals, primary, fallbacks, intent, f)

    # Intent-level hard cap on distinct backends (§4.3): clamp silent widening.
    backend_cap = _intent_backend_cap(intent, f)
    max_backends_requested = max_backends
    budget_clamped = max_backends > backend_cap
    if budget_clamped:
        assumptions.append(
            f"budget_clamped=true: requested max_backends={max_backends_requested} exceeds "
            f"intent '{intent}' hard cap {backend_cap}; clamped to {backend_cap}. "
            "The Agent cannot silently widen the standard route."
        )
        max_backends = backend_cap

    primary, fallbacks, subgoals = _apply_budget(primary, fallbacks, subgoals, max_backends, assumptions)
    max_calls = _max_calls(intent, f)

    constraints = {
        "subject": subject,
        "from_date": from_date or None,
        "to_date": to_date or None,
        "needs_fulltext": needs_fulltext,
        "resource_type": resource_type,
        "max_backends": max_backends,
        "allow_paid_web": allow_paid_web,
        "date_window_required": bool(f["latest"]) and not (from_date and to_date),
        "detected_doi": f["doi"],
    }
    query_strategy = _query_strategy(intent, f, primary, fallbacks, from_date, to_date)
    execution_steps = _execution_steps(subgoals, primary, fallbacks)

    health_snapshot = {b: (backend_health or {}).get(b, "unknown") for b in
                       sorted({p["backend"] for p in primary + fallbacks})}

    plan_core = {
        "schema_version": SCHEMA_VERSION,
        "policy_version": POLICY_VERSION,
        "intent": intent,
        "subgoals": subgoals,
        "constraints": constraints,
        "primary": primary,
        "fallbacks": fallbacks,
        "avoid": avoid,
        "max_backends": max_backends,
        "max_calls": max_calls,
        "paid_web_allowed": allow_paid_web,
    }
    plan = dict(plan_core)
    plan["plan_id"] = _plan_id(plan_core)
    plan["budget_clamped"] = budget_clamped
    plan["max_backends_requested"] = max_backends_requested
    plan["assumptions"] = assumptions
    plan["backend_health_note"] = "process readiness only; ready != upstream API healthy"
    plan["backend_health"] = health_snapshot
    plan["query_strategy"] = query_strategy
    plan["execution_steps"] = execution_steps
    plan["stop_conditions"] = STOP_CONDITIONS
    plan["evidence_requirements"] = EVIDENCE_REQUIREMENTS
    plan["execution_required"] = True
    return plan