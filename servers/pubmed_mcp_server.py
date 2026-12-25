#!/usr/bin/env python3
"""PubMed adapter: E-utilities search/fetch/links, MeSH, citation matching, ID conversion, PMC full
text and citation formatting.

Ports @cyanheads/pubmed-mcp-server 1.x (Apache-2.0). academic_http owns retry, the NCBI per-host
spacing, the deadline and redaction; this adapter owns E-utility parameter construction, the
GET→POST switch, the 200-OK rejection predicate and every XML projection. Node rendered markdown;
every tool here returns one JSON string.
"""

import json
import os
import re
import urllib.parse
import xml.etree.ElementTree as ET

from academic_common import _respond
from academic_http import CONTACT_EMAIL, HttpError, RetryPolicy, fetch, fetch_json
from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel, Field


mcp = FastMCP("pubmed", log_level="ERROR")

EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
IDCONV_URL = "https://pmc.ncbi.nlm.nih.gov/tools/idconv/api/v1/articles/"
UNPAYWALL_BASE = "https://api.unpaywall.org/v2"
TOOL_IDENTIFIER = "academic-research-mcp"
# Node: switch to a form-urlencoded POST once the encoded query exceeds 2000 characters.
POST_THRESHOLD = 2000
# Node: six retries after the first attempt inside a 60s total budget; the backoff shape
# (min(1000*2^n, 30000) ± 25%) comes from the transport's NCBI rate entry.
RETRY = RetryPolicy(attempts=7, deadline=60.0)
HTML_RATE_LIMITED = "NCBI API returned an HTML response instead of XML — likely rate-limited."

SUPERSCRIPT = {"0": "⁰", "1": "¹", "2": "²", "3": "³", "4": "⁴", "5": "⁵", "6": "⁶", "7": "⁷",
               "8": "⁸", "9": "⁹", "+": "⁺", "-": "⁻", "−": "⁻", "=": "⁼", "(": "⁽", ")": "⁾",
               "n": "ⁿ", "i": "ⁱ"}
SUBSCRIPT = {"0": "₀", "1": "₁", "2": "₂", "3": "₃", "4": "₄", "5": "₅", "6": "₆", "7": "₇",
             "8": "₈", "9": "₉", "+": "₊", "-": "₋", "−": "₋", "=": "₌", "(": "₍", ")": "₎"}

DOI_RE = re.compile(r"^10\.")
PMID_RE = re.compile(r"^\d+$")
PMCID_RE = re.compile(r"^PMC(\d+)$", re.IGNORECASE)
DATE_RE = re.compile(r"^$|^\d{4}([/\-.]\d{1,2}([/\-.]\d{1,2})?)?$")
NCBI_DATE_RE = re.compile(r"^(\d{4})(?:\s+([A-Za-z]{3})(?:[/-][A-Za-z]{3})?(?:\s+(\d{1,2}))?)?$")
MONTHS = {"Jan": "01", "Feb": "02", "Mar": "03", "Apr": "04", "May": "05", "Jun": "06",
          "Jul": "07", "Aug": "08", "Sep": "09", "Oct": "10", "Nov": "11", "Dec": "12"}
PMC_NOT_FOUND_RE = re.compile(r"^identifier not found in pmc$", re.IGNORECASE)
PMC_NOT_FOUND_REWRITE = ("Not in PMC ID Converter. Article may still exist in PubMed — try "
                        "pubmed_fetch_articles (PMID → DOI) or pubmed_search_articles.")
# Case-sensitive: PMC full text carries a lowercase <error id="…"> that is data, not a failure.
ERROR_TAG_RE = re.compile(r"<(?:ERROR|CannotRetrievePMID)(?:\s[^>]*)?>")
HTML_BODY_RE = re.compile(r"^\s*<(!DOCTYPE\s+html|html[\s>])", re.IGNORECASE)
DOCTYPE_RE = re.compile(r"<!DOCTYPE[^>]*>", re.IGNORECASE)
CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]+")
NCBI_TRACE_RE = re.compile(r"NCBI C\+\+ Exception|CException|CTxRawClient")
NCBI_RESET_RE = re.compile(r"closed connection|EOF|Read failed")

NO_RESULT_NOTICE = ("No results matched your query. Try running pubmed_spell_check for a suggested "
                    "correction or broaden the query.")
FILTERED_NOTICE = ("No results matched your query with the applied filters. Try removing filters "
                   "(e.g. dateRange, publicationTypes, meshTerms), broadening dates, or verifying "
                   "author/journal spelling.")
MESH_EMPTY_NOTICE = ('No MeSH descriptors matched "{query}". Try `pubmed_spell_check` for a '
                     'suggested correction, broaden the term, or use `pubmed_search_articles` for '
                     'free-text discovery against article metadata.')

SORTS = ("relevance", "pub_date", "author", "journal")
SORT_PARAM = {"journal": "JournalName"}
DATE_TYPES = ("pdat", "mdat", "edat")
SPECIES = ("humans", "animals")
RELATIONSHIPS = ("similar", "cited_by", "references")
ID_TYPES = ("pmcid", "pmid", "doi")
CITATION_STYLES = ("apa", "mla", "bibtex", "ris")
FULLTEXT_CHAR_BUDGET = 200_000
BIBTEX_ENTRY_TYPE = {"Book": "book", "Book Chapter": "inbook", "Preprint": "misc"}
RIS_REFERENCE_TYPE = {"Book": "BOOK", "Book Chapter": "CHAP", "Preprint": "GEN"}


class Citation(BaseModel):
    """One partial bibliographic reference for ECitMatch."""

    journal: str | None = Field(None, description='Journal title or ISO abbreviation '
                                                   '(e.g. "proc natl acad sci u s a")')
    year: str | None = Field(None, description='Publication year (e.g. "1991")')
    volume: str | None = Field(None, description="Volume number")
    first_page: str | None = Field(None, description="First page number")
    author_name: str | None = Field(None, description='Author name, typically "lastname initials" '
                                                      '(e.g. "mann bj")')
    key: str | None = Field(None, description="Arbitrary label to track this citation in results; "
                                              "auto-assigned when omitted")


# --- Text and XML helpers -------------------------------------------------------------------
def _own(node):
    """The element's own text, as Node's getText saw it (children are not included)."""
    return (node.text or "").strip() if node is not None else ""


def _raw(node):
    return "".join(node.itertext()) if node is not None else ""


def _jats(node):
    """JATS text: every descendant in document order, whitespace collapsed and trimmed."""
    return re.sub(r"\s+", " ", _raw(node)).strip()


def _mapped(content, table, prefix):
    mapped = [table.get(char) for char in content]
    return prefix + content if any(value is None for value in mapped) else "".join(mapped)


def _flat(node):
    """Mixed-content text; <sup>/<sub>/<inf> become Unicode as Node's flattenInlineMarkup did."""
    if node is None:
        return ""
    parts = [node.text or ""]
    for child in node:
        if isinstance(child.tag, str):
            inner = _flat(child)
            if child.tag == "sup":
                inner = _mapped(inner, SUPERSCRIPT, "^")
            elif child.tag in ("sub", "inf"):
                inner = _mapped(inner, SUBSCRIPT, "_")
            parts.append(inner)
        parts.append(child.tail or "")
    return "".join(parts)


def _s(node):
    return _flat(node).strip()


def _int(value):
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return 0


def _clean(value):
    """Node ran every query fragment through sanitizeString; no Python equivalent exists, so
    control characters are the only thing stripped here."""
    return CONTROL_RE.sub(" ", value).strip() if isinstance(value, str) else value


def _phrase(value):
    """A filter value enters the query as one quoted phrase, so an operator inside it cannot
    rewrite the query; a quote cannot be escaped inside a phrase, so it is dropped."""
    return str(value).replace('"', "")


def _quoted(value):
    return urllib.parse.quote(value, safe="!~*'()")


class _NoDoctypeBuilder(ET.TreeBuilder):
    """NCBI payloads are untrusted input; a surviving DOCTYPE would enable entity expansion."""

    def doctype(self, name, pubid, system):
        raise ValueError(f"NCBI payload declared a DOCTYPE ({name}); refusing to parse it")


def _parse_xml(text):
    return ET.fromstring(DOCTYPE_RE.sub("", text), parser=ET.XMLParser(target=_NoDoctypeBuilder()))


def _require_root(root, tag, label):
    """E-utilities wrappers are fixed per endpoint; a wrong root is a malformed response."""
    if root.tag != tag:
        raise ValueError(f"Invalid {label} response from NCBI: missing {tag}")
    return root


def _sanitize_ncbi_error(message):
    if not NCBI_TRACE_RE.search(message):
        return message
    if NCBI_RESET_RE.search(message):
        return "NCBI API temporarily unavailable (connection reset) — try again in a few seconds."
    return "NCBI API returned an internal error — try again in a few seconds."


def _ncbi_messages(text):
    try:
        root = _parse_xml(text)
    except (ET.ParseError, ValueError):
        return ["Unknown NCBI API error."]
    errors = [_s(node) for node in root.iter() if node.tag in ("ERROR", "CannotRetrievePMID")]
    errors = [_sanitize_ncbi_error(value) for value in errors if value]
    if errors:
        return errors
    warnings = []
    for path in ("eSearchResult/ErrorList/PhraseNotFound", "eSearchResult/ErrorList/FieldNotFound",
                 "eSearchResult/WarningList/QuotedPhraseNotFound",
                 "eSearchResult/WarningList/OutputMessage"):
        warnings.extend(f"Warning: {value}" for value in (_s(n) for n in root.findall(path)) if value)
    return warnings or ["Unknown NCBI API error."]


def _reject(body):
    """The transport asks this about every 200 body; a message turns it into a retried failure."""
    text = body.decode("utf-8", "replace") if isinstance(body, bytes) else str(body)
    if HTML_BODY_RE.match(text):
        return HTML_RATE_LIMITED
    if ERROR_TAG_RE.search(text):
        return "NCBI API Error: " + "; ".join(_ncbi_messages(text))
    return None


# --- NCBI client ---------------------------------------------------------------------------
def _pairs(params):
    credentials = [("tool", TOOL_IDENTIFIER), ("email", _email()), ("api_key", _api_key())]
    return [(name, str(value)) for name, value in credentials + list(params.items())
            if value is not None]


def _email():
    return os.environ.get("NCBI_ADMIN_EMAIL") or CONTACT_EMAIL or None


def _api_key():
    return os.environ.get("NCBI_API_KEY") or None


def _eutils(endpoint, params, *, use_post=False, parse="xml"):
    query = urllib.parse.urlencode(_pairs(params))
    url = f"{EUTILS}/{endpoint}{'' if '.' in endpoint else '.fcgi'}"
    headers = {"Accept": "*/*"}
    if use_post or len(query) > POST_THRESHOLD:
        data = fetch(url, headers={**headers, "Content-Type": "application/x-www-form-urlencoded"},
                     method="POST", body=query, idempotent=True, retry=RETRY, reject=_reject)
    else:
        data = fetch(f"{url}?{query}" if query else url, headers=headers, retry=RETRY,
                     reject=_reject)
    text = data.decode("utf-8", "replace") if isinstance(data, bytes) else str(data)
    return text if parse == "text" else _parse_xml(text)


def _esearch(params):
    result = _require_root(_eutils("esearch", params), "eSearchResult", "ESearch")
    return {
        "count": _int(_own(result.find("Count"))),
        "idList": [_s(node) for node in result.findall("IdList/Id")],
        "queryKey": _own(result.find("QueryKey")) or None,
        "webEnv": _own(result.find("WebEnv")) or None,
        "queryTranslation": _s(result.find("QueryTranslation")) or None,
    }


def _id_convert(ids, idtype=None):
    # The converter takes a comma-separated list, so a comma inside an id would be read as a
    # second id; refuse instead of submitting the wrong request.
    for value in ids:
        if "," in str(value):
            raise ValueError(f"id must not contain a comma: {value!r}")
    params = [("tool", TOOL_IDENTIFIER), ("email", _email()), ("ids", ",".join(ids)),
              ("format", "json")]
    if idtype:
        params.append(("idtype", idtype))
    query = urllib.parse.urlencode([(name, str(value)) for name, value in params if value is not None])
    data = fetch(f"{IDCONV_URL}?{query}", headers={"Accept": "application/json"}, retry=RETRY,
                 reject=_reject)
    parsed = json.loads(data.decode("utf-8", "replace") if isinstance(data, bytes) else data)
    if not isinstance(parsed, dict):
        raise ValueError("Invalid ID Converter response from NCBI")
    status = parsed.get("status")
    if status is not None and status != "ok":
        raise ValueError(f"ID Converter returned an error: {parsed.get('message') or status}")
    if "records" not in parsed:
        raise ValueError("Invalid ID Converter response from NCBI: missing records")
    return parsed.get("records") or []


def _normalize_doi(doi):
    value = re.sub(r"^doi:", "", str(doi).strip(), flags=re.IGNORECASE)
    value = re.sub(r"^https?://(dx\.)?doi\.org/", "", value, flags=re.IGNORECASE)
    return value if DOI_RE.match(value) else None


def _unpaywall_resolve(doi):
    """Return (kind, payload): "found" with the OA location, "no-oa" with a reason, or
    "service-error" with a detail."""
    normalized = _normalize_doi(doi)
    if not normalized:
        return "no-oa", "Invalid DOI format"
    url = f"{UNPAYWALL_BASE}/{_quoted(normalized)}?email={_quoted(CONTACT_EMAIL)}"
    try:
        record = fetch_json(url, headers={"Accept": "application/json"}, retry=RETRY)
    except HttpError as exc:
        if exc.status == 404:
            return "no-oa", "DOI unknown to Unpaywall"
        if exc.status == 422:
            return "no-oa", "Invalid DOI format"
        return "service-error", str(exc)
    if not record.get("is_oa"):
        return "no-oa", "No open-access copy indexed"
    locations = record.get("oa_locations") or [None]
    location = record.get("best_oa_location") or locations[0]
    if not location or not location.get("url"):
        return "no-oa", "OA flagged but no usable location URL"
    return "found", location


# --- Article parser ------------------------------------------------------------------------
def _authors(author_list):
    affiliations, index_of, authors = [], {}, []
    for node in author_list.findall("Author") if author_list is not None else []:
        collective = _s(node.find("CollectiveName"))
        if collective:
            authors.append({"collectiveName": collective})
            continue
        indices = []
        for info in node.findall("AffiliationInfo"):
            text = _s(info.find("Affiliation"))
            if not text:
                continue
            if text not in index_of:
                index_of[text] = len(affiliations)
                affiliations.append(text)
            indices.append(index_of[text])
        orcid = next((value for ident in node.findall("Identifier")
                      if ident.get("Source") == "ORCID" and (value := _s(ident))), None)
        entry = {"lastName": _s(node.find("LastName")), "firstName": _s(node.find("ForeName")),
                 "initials": _s(node.find("Initials"))}
        if indices:
            entry["affiliationIndices"] = indices
        if orcid:
            entry["orcid"] = orcid
        authors.append(entry)
    return authors, affiliations


def _journal_info(journal, article):
    if journal is None:
        return None
    issue = journal.find("JournalIssue")
    pub_date = issue.find("PubDate") if issue is not None else None
    medline_date = _own(pub_date.find("MedlineDate")) if pub_date is not None else ""
    year = _own(pub_date.find("Year")) if pub_date is not None else ""
    if not year:
        match = re.search(r"\d{4}", medline_date)
        year = match.group(0) if match else ""
    publication_date = {}
    if year:
        publication_date["year"] = year
    for name, key in (("Month", "month"), ("Day", "day")):
        value = _own(pub_date.find(name)) if pub_date is not None else ""
        if value:
            publication_date[key] = value
    if medline_date:
        publication_date["medlineDate"] = medline_date
    issn_node = journal.find("ISSN")
    issn = _s(issn_node) if issn_node is not None else ""
    info = {
        "title": _s(journal.find("Title")),
        "isoAbbreviation": _s(journal.find("ISOAbbreviation")),
        "volume": _own(issue.find("Volume")) if issue is not None else "",
        "issue": _own(issue.find("Issue")) if issue is not None else "",
        "pages": _s(article.find("Pagination/MedlinePgn")) if article is not None else "",
        "publicationDate": publication_date,
    }
    if issn:
        info["eIssn" if issn_node.get("IssnType") == "Electronic" else "issn"] = issn
    return info


def _mesh_terms(mesh_list):
    terms = []
    for heading in mesh_list.findall("MeshHeading") if mesh_list is not None else []:
        descriptor = heading.find("DescriptorName")
        qualifiers = []
        for node in heading.findall("QualifierName"):
            name = _s(node)
            if not name:
                continue
            entry = {"qualifierName": name, "isMajorTopic": node.get("MajorTopicYN") == "Y"}
            if node.get("UI"):
                entry["qualifierUi"] = node.get("UI")
            qualifiers.append(entry)
        term = {"descriptorName": _s(descriptor),
                "isMajorTopic": (heading.get("MajorTopicYN") == "Y"
                                 or (descriptor is not None
                                     and descriptor.get("MajorTopicYN") == "Y")
                                 or any(q["isMajorTopic"] for q in qualifiers))}
        if descriptor is not None and descriptor.get("UI"):
            term["descriptorUi"] = descriptor.get("UI")
        if qualifiers:
            term["qualifiers"] = qualifiers
        terms.append(term)
    return terms


def _article_id_value(lists, kind):
    for node_list in lists:
        if node_list is None:
            continue
        for node in node_list.findall("ArticleId"):
            if node.get("IdType") == kind and _s(node):
                return _s(node)
    return None


def _elocation_doi(article):
    elocations = article.findall("ELocationID")
    for node in elocations:
        if node.get("EIdType") == "doi" and node.get("ValidYN") == "Y" and _s(node):
            return _s(node)
    for node in elocations:
        if node.get("EIdType") == "doi" and _s(node):
            return _s(node)
    return None


def _article(node, include_mesh=True, include_grants=False):
    medline = node.find("MedlineCitation")
    article = medline.find("Article") if medline is not None else None
    pubmed_ids = node.find("PubmedData/ArticleIdList")
    authors, affiliations = _authors(article.find("AuthorList") if article is not None else None)

    abstract = None
    if article is not None and article.find("Abstract") is not None:
        parts = []
        for node_text in article.findall("Abstract/AbstractText"):
            text = _s(node_text)
            label = (node_text.get("Label") or "").strip()
            if label and text:
                parts.append(f"{label}: {text}")
            elif text:
                parts.append(text)
        abstract = "\n\n".join(parts).strip() or None

    record = {
        "pmid": _s(medline.find("PMID")) if medline is not None else "",
        "title": _s(article.find("ArticleTitle")) if article is not None else "",
    }
    if abstract is not None:
        record["abstractText"] = abstract
    if affiliations:
        record["affiliations"] = affiliations
    record["authors"] = authors
    journal_info = _journal_info(article.find("Journal") if article is not None else None, article)
    if journal_info is not None:
        record["journalInfo"] = journal_info
    publication_types = [value for value in
                         (_s(n) for n in (article.findall("PublicationTypeList/PublicationType")
                                          if article is not None else [])) if value]
    if publication_types:
        record["publicationTypes"] = publication_types
    keyword_lists = (medline.findall("KeywordList") if medline is not None else []) or \
        (article.findall("KeywordList") if article is not None else [])
    keywords = [value for node in keyword_lists for value in (_s(k) for k in node.findall("Keyword"))
                if value]
    if keywords:
        record["keywords"] = keywords
    if include_mesh:
        mesh = _mesh_terms(medline.find("MeshHeadingList") if medline is not None else None)
        if mesh:
            record["meshTerms"] = mesh
    if include_grants and article is not None and article.find("GrantList") is not None:
        grants = []
        for node_grant in article.findall("GrantList/Grant"):
            entry = {}
            for name, key in (("GrantID", "grantId"), ("Acronym", "acronym"), ("Agency", "agency"),
                              ("Country", "country")):
                value = _s(node_grant.find(name))
                if value:
                    entry[key] = value
            if entry:
                grants.append(entry)
        if grants:
            record["grantList"] = grants
    if article is not None:
        doi = _elocation_doi(article) or _article_id_value([article.find("ArticleIdList")], "doi")
    else:
        doi = None
    doi = doi or _article_id_value([pubmed_ids], "doi")
    if doi:
        record["doi"] = doi
    pmc_id = _article_id_value([article.find("ArticleIdList") if article is not None else None,
                                pubmed_ids], "pmc")
    if pmc_id:
        record["pmcId"] = pmc_id
    if article is not None:
        dates = [{"dateType": node_date.get("DateType") or "", "year": _own(node_date.find("Year")),
                  "month": _own(node_date.find("Month")), "day": _own(node_date.find("Day"))}
                 for node_date in article.findall("ArticleDate")]
        if dates:
            record["articleDates"] = dates
    return record


# --- ESummary parsers ----------------------------------------------------------------------
def _format_esummary_authors(names):
    if not names:
        return ""
    return ", ".join(names[:3]) + (", et al." if len(names) > 3 else "")


def _ncbi_date(value):
    match = NCBI_DATE_RE.match(value.strip()) if value else None
    if not match:
        return None
    year, month, day = match.groups()
    if month:
        number = MONTHS.get(month)
        if not number:
            return None
        return f"{year}-{number}-{day.zfill(2)}" if day else f"{year}-{number}-01"
    return f"{year}-01-01"


def _summary_v2(doc):
    ids = doc.findall("ArticleIds/ArticleId")

    def identifier(kind):
        for node in ids:
            # v2.0 carries the type and value as child elements; the old DocSum uses an attribute.
            found = _own(node.find("IdType")) or node.get("IdType") or node.get("idtype") or ""
            if found.lower() != kind:
                continue
            value = node.find("Value")
            return _own(value) if value is not None else _own(node)
        return ""

    names = []
    for author in doc.findall("Authors/Author"):
        name = _s(author.find("Name")) or _s(author)
        if name:
            names.append(name)
    return {
        "pmid": doc.get("uid") or _own(doc.find("Id")),
        "title": _s(doc.find("Title")),
        "authors": _format_esummary_authors(names),
        "source": _s(doc.find("Source")) or _s(doc.find("FullJournalName")) or _s(doc.find("SO")),
        "doi": _s(doc.find("DOI")) or identifier("doi"),
        "pmcId": identifier("pmc"),
        "pubDate": _ncbi_date(_s(doc.find("PubDate"))),
        "epubDate": _ncbi_date(_s(doc.find("EPubDate"))),
    }


def _item(doc, name, type_=None):
    for node in doc.findall("Item"):
        if node.get("Name") == name and (type_ is None or node.get("Type") == type_):
            return node
    return None


def _item_value(doc, names, type_=None):
    for name in (names if isinstance(names, (list, tuple)) else [names]):
        node = _item(doc, name, type_)
        if node is not None:
            return _own(node)
    return None


def _summary_old(doc):
    names = []
    author_list = _item(doc, "AuthorList", "List")
    pool = author_list.findall("Item") if author_list is not None else doc.findall("Item")
    for node in pool:
        if node.get("Name") == "Author" and node.get("Type") == "String":
            names.append(_own(node))
    article_ids = _item(doc, "ArticleIds", "List")
    ids = article_ids.findall("Item") if article_ids is not None else []

    def identifier(kind):
        for node in ids:
            if node.get("Name") == kind:
                return _own(node)
        return ""

    return {
        "pmid": _own(doc.find("Id")),
        "title": _item_value(doc, "Title", "String"),
        "authors": _format_esummary_authors(names),
        "source": _item_value(doc, ["Source", "FullJournalName", "SO"], "String"),
        "doi": identifier("doi"),
        "pmcId": identifier("pmc"),
        "pubDate": _ncbi_date(_item_value(doc, ["PubDate", "ArticleDate"], "Date")),
        "epubDate": _ncbi_date(_item_value(doc, "EPubDate", "Date")),
    }


def _brief_summaries(root):
    docs = root.findall("DocumentSummarySet/DocumentSummary")
    if docs:
        return [_summary_v2(doc) for doc in docs]
    return [_summary_old(doc) for doc in root.findall("DocSum")]


def _esummary(params):
    return _brief_summaries(_eutils("esummary", params))


def _compact(summary):
    return {key: value for key, value in summary.items() if value}


# --- PMC JATS parser -----------------------------------------------------------------------
def _jats_article_id(article_meta, kind):
    if article_meta is None:
        return None
    for node in article_meta.findall("article-id"):
        if node.get("pub-id-type") == kind:
            return _jats(node) or None
    return None


def _jats_authors(article_meta):
    authors = []
    for group in article_meta.findall("contrib-group") if article_meta is not None else []:
        for contrib in group.findall("contrib"):
            contrib_type = contrib.get("contrib-type")
            if contrib_type and contrib_type != "author":
                continue
            collab = contrib.find("collab")
            if collab is not None:
                collective = _jats(collab)
                if collective:
                    authors.append({"collectiveName": collective})
                continue
            name_node = contrib.find("name")
            if name_node is None:
                continue
            entry = {}
            last = _jats(name_node.find("surname"))
            given = _jats(name_node.find("given-names"))
            if last:
                entry["lastName"] = last
            if given:
                entry["givenNames"] = given
            authors.append(entry)
    return authors


def _jats_journal(journal_meta, article_meta):
    if journal_meta is None:
        return None
    group = journal_meta.find("journal-title-group")
    title = _jats(group.find("journal-title")) if group is not None else ""
    if not title:
        title = _jats(journal_meta.find("journal-title"))
    issn_nodes = journal_meta.findall("issn")
    issn = _jats(issn_nodes[0]) if issn_nodes else ""
    volume = _jats(article_meta.find("volume")) if article_meta is not None else ""
    issue = _jats(article_meta.find("issue")) if article_meta is not None else ""
    first = _jats(article_meta.find("fpage")) if article_meta is not None else ""
    last = _jats(article_meta.find("lpage")) if article_meta is not None else ""
    pages = f"{first}-{last}" if first and last else first
    if not (title or issn or volume or issue or pages):
        return None
    record = {}
    for key, value in (("title", title), ("issn", issn), ("volume", volume), ("issue", issue),
                       ("pages", pages)):
        if value:
            record[key] = value
    return record


def _jats_pub_date(article_meta):
    dates = article_meta.findall("pub-date") if article_meta is not None else []
    if not dates:
        return None
    preferred = next((node for node in dates if node.get("pub-type") == "epub"), None)
    if preferred is None:
        preferred = next((node for node in dates if node.get("pub-type") == "ppub"), None)
    if preferred is None:
        preferred = next((node for node in dates if node.get("date-type") == "pub"), None)
    if preferred is None:
        preferred = dates[0]
    year = _jats(preferred.find("year"))
    if not year:
        return None
    record = {"year": year}
    for key in ("month", "day"):
        value = _jats(preferred.find(key))
        if value:
            record[key] = value
    return record


def _jats_abstract(article_meta):
    node = article_meta.find("abstract") if article_meta is not None else None
    if node is None:
        return None
    sections = node.findall("sec")
    if sections:
        parts = []
        for sec in sections:
            title = _jats(sec.find("title"))
            text = " ".join(value for value in (_jats(p) for p in sec.findall("p")) if value)
            if title and text:
                parts.append(f"{title}: {text}")
            elif text:
                parts.append(text)
        return "\n\n".join(parts).strip() or None
    paragraphs = node.findall("p")
    if paragraphs:
        return " ".join(value for value in (_jats(p) for p in paragraphs) if value) or None
    return _jats(node) or None


def _jats_section(sec):
    title = _jats(sec.find("title"))
    label = _jats(sec.find("label"))
    text = "\n\n".join(value for value in (_jats(p) for p in sec.findall("p")) if value)
    subsections = [value for value in (_jats_section(child) for child in sec.findall("sec"))
                   if value is not None]
    if not text and not subsections:
        return None
    record = {}
    if title:
        record["title"] = title
    if label:
        record["label"] = label
    record["text"] = text
    if subsections:
        record["subsections"] = subsections
    return record


def _jats_sections(body):
    sections, pending = [], []
    if body is None:
        return sections
    for child in body:
        if not isinstance(child.tag, str):
            continue
        if child.tag == "p":
            text = _jats(child)
            if text:
                pending.append(text)
        elif child.tag == "sec":
            if pending:
                sections.append({"text": "\n\n".join(pending)})
                pending = []
            section = _jats_section(child)
            if section is not None:
                sections.append(section)
    if pending:
        sections.append({"text": "\n\n".join(pending)})
    return sections


def _cap_section(section, budget):
    """Copy a section tree, truncating text depth-first so it uses at most budget characters."""
    used, truncated = 0, False
    result = {key: value for key, value in section.items() if key not in ("text", "subsections")}
    text = section.get("text") or ""
    if len(text) > budget:
        result["text"] = text[:budget]
        used, budget, truncated = budget, 0, True
    else:
        result["text"] = text
        used = len(text)
        budget -= used
    kept = []
    for child in section.get("subsections") or []:
        if truncated or budget <= 0:
            truncated = True
            break
        capped, child_used, child_truncated = _cap_section(child, budget)
        used += child_used
        budget -= child_used
        kept.append(capped)
        if child_truncated:
            truncated = True
            break
    if kept:
        result["subsections"] = kept
    return result, used, truncated


def _jats_references(back):
    ref_list = back.find("ref-list") if back is not None else None
    results = []
    for ref in ref_list.findall("ref") if ref_list is not None else []:
        node = ref.find("mixed-citation")
        if node is None:
            node = ref.find("element-citation")
        if node is None:
            continue
        citation = _jats(node)
        if not citation:
            continue
        entry = {}
        if ref.get("id"):
            entry["id"] = ref.get("id")
        label = _jats(ref.find("label"))
        if label:
            entry["label"] = label
        entry["citation"] = citation
        results.append(entry)
    return results


def _pmc_article(node):
    front = node.find("front")
    article_meta = front.find("article-meta") if front is not None else None
    journal_meta = front.find("journal-meta") if front is not None else None
    raw_pmc_id = _jats_article_id(article_meta, "pmcid") or _jats_article_id(article_meta, "pmc-uid") or ""
    pmc_id = (raw_pmc_id if raw_pmc_id.upper().startswith("PMC") else f"PMC{raw_pmc_id}") if raw_pmc_id else ""
    record = {"pmcId": pmc_id} if pmc_id else {}
    pmid = _jats_article_id(article_meta, "pmid")
    if pmid:
        record["pmid"] = pmid
    doi = _jats_article_id(article_meta, "doi")
    if doi:
        record["doi"] = doi
    title = _jats(article_meta.find("title-group/article-title")) if article_meta is not None else ""
    if title:
        record["title"] = title
    authors = _jats_authors(article_meta)
    if authors:
        record["authors"] = authors
    affiliations = [value for value in
                   (_jats(node_aff) for node_aff in (article_meta.findall("aff")
                                                     if article_meta is not None else [])) if value]
    if affiliations:
        record["affiliations"] = affiliations
    journal = _jats_journal(journal_meta, article_meta)
    if journal is not None:
        record["journal"] = journal
    publication_date = _jats_pub_date(article_meta)
    if publication_date is not None:
        record["publicationDate"] = publication_date
    abstract = _jats_abstract(article_meta)
    if abstract:
        record["abstract"] = abstract
    keywords = [value for group in (article_meta.findall("kwd-group")
                                    if article_meta is not None else [])
                for value in (_jats(kwd) for kwd in group.findall("kwd")) if value]
    if keywords:
        record["keywords"] = keywords
    record["sections"] = _jats_sections(node.find("body"))
    references = _jats_references(node.find("back"))
    if references:
        record["references"] = references
    if node.get("article-type"):
        record["articleType"] = node.get("article-type")
    if pmc_id:
        record["pmcUrl"] = f"https://www.ncbi.nlm.nih.gov/pmc/articles/{pmc_id}/"
    if pmid:
        record["pubmedUrl"] = f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/"
    return record


# --- Citation formatters -------------------------------------------------------------------
def _year(article):
    year = (article.get("journalInfo") or {}).get("publicationDate", {}).get("year")
    if year:
        return year
    for date in article.get("articleDates") or []:
        if date.get("year"):
            return date["year"]
    return "n.d."


def _split_pages(pages):
    if not pages:
        return {}
    parts = [part.strip() for part in re.split(r"[-–—]", pages)]
    start = parts[0] if parts else ""
    end = parts[1] if len(parts) > 1 else ""
    if start and end and len(end) < len(start):
        end = start[:len(start) - len(end)] + end
    if start and end:
        return {"start": start, "end": end}
    return {"start": start} if start else {}


def _collapse(text):
    return re.sub(r"\s+", " ", text).strip()


def _first_mapped(types, table, fallback):
    for value in types or []:
        mapped = table.get(value)
        if mapped:
            return mapped
    return fallback


def _escape_bibtex(text):
    def replace(match):
        char = match.group(0)
        if char == "\\":
            return "\\textbackslash{}"
        if char == "~":
            return "\\textasciitilde{}"
        if char == "^":
            return "\\textasciicircum{}"
        return "\\" + char

    return re.sub(r"[\\&%$#_{}~^]", replace, text)


def _author_apa(author):
    if author.get("collectiveName"):
        return author["collectiveName"]
    last = author.get("lastName") or ""
    initials = author.get("initials")
    if not initials:
        parts = [part for part in re.split(r"[\s-]+", author.get("firstName") or "") if part]
        initials = " ".join(f"{part[0]}." for part in parts) if parts else None
    if not initials:
        return last
    formatted = " ".join(f"{char}." for char in re.sub(r"[^A-Za-z]", "", initials))
    return formatted if not last else f"{last}, {formatted}"


def _authors_apa(authors):
    formatted = [_author_apa(author) for author in authors]
    if not formatted:
        return ""
    if len(formatted) == 1:
        return formatted[0]
    if len(formatted) == 2:
        return f"{formatted[0]}, & {formatted[1]}"
    if len(formatted) <= 20:
        return f"{', '.join(formatted[:-1])}, & {formatted[-1]}"
    return f"{', '.join(formatted[:19])}, ... {formatted[-1]}"


def _author_mla(author, is_first):
    if author.get("collectiveName"):
        return author["collectiveName"]
    last = author.get("lastName") or ""
    first = author.get("firstName") or ""
    if not last and not first:
        return ""
    if not first:
        return last
    if not last:
        return first
    return f"{last}, {first}" if is_first else f"{first} {last}"


def _authors_mla(authors):
    if not authors:
        return ""
    if len(authors) == 1:
        return _author_mla(authors[0], True)
    if len(authors) == 2:
        return f"{_author_mla(authors[0], True)}, and {_author_mla(authors[1], False)}"
    return f"{_author_mla(authors[0], True)}, et al."


def _author_bibtex(author):
    if author.get("collectiveName"):
        return "{" + _escape_bibtex(author["collectiveName"]) + "}"
    last = _escape_bibtex(author["lastName"]) if author.get("lastName") else ""
    first = _escape_bibtex(author["firstName"]) if author.get("firstName") else ""
    if not last and not first:
        return ""
    if not first:
        return "{" + last + "}"
    if not last:
        return first
    return "{" + last + "}, " + first


def _keywords(article):
    merged = {}
    for value in article.get("keywords") or []:
        merged[value] = None
    for term in article.get("meshTerms") or []:
        if term.get("descriptorName"):
            merged[term["descriptorName"]] = None
    return list(merged)


def _format_apa(article):
    parts = []
    author_str = _authors_apa(article["authors"]) if article.get("authors") else ""
    if author_str:
        parts.append(author_str if author_str.endswith(".") else f"{author_str}.")
    parts.append(f"({_year(article)}).")
    if article.get("title"):
        parts.append(re.sub(r"\.\s*$", "", article["title"]) + ".")
    journal = article.get("journalInfo") or {}
    if journal.get("title"):
        part = f"*{journal['title']}*"
        if journal.get("volume"):
            part += f", *{journal['volume']}*"
            if journal.get("issue"):
                part += f"({journal['issue']})"
        if journal.get("pages"):
            part += f", {journal['pages']}"
        parts.append(part + ".")
    if article.get("doi"):
        parts.append(f"https://doi.org/{article['doi']}")
    return " ".join(parts)


def _format_mla(article):
    parts = []
    author_str = _authors_mla(article["authors"]) if article.get("authors") else ""
    if author_str:
        parts.append(author_str if author_str.endswith(".") else f"{author_str}.")
    if article.get("title"):
        title = re.sub(r"\.\s*$", "", article["title"].strip())
        parts.append(f'"{title}."')
    journal = article.get("journalInfo") or {}
    if journal.get("title"):
        details = [f"*{journal['title']}*"]
        if journal.get("volume"):
            details.append(f"vol. {journal['volume']}")
        if journal.get("issue"):
            details.append(f"no. {journal['issue']}")
        year = _year(article)
        if year != "n.d.":
            details.append(year)
        if journal.get("pages"):
            prefix = "pp." if re.search(r"[-–—]", journal["pages"]) else "p."
            details.append(f"{prefix} {journal['pages']}")
        parts.append(", ".join(details) + ".")
    if article.get("doi"):
        parts.append(f"https://doi.org/{article['doi']}.")
    return " ".join(parts)


def _format_bibtex(article):
    entry_type = _first_mapped(article.get("publicationTypes"), BIBTEX_ENTRY_TYPE, "article")
    fields = []
    if article.get("authors"):
        author_str = " and ".join(value for value in
                                  (_author_bibtex(author) for author in article["authors"]) if value)
        if author_str:
            fields.append(("author", author_str))
    if article.get("title"):
        title = re.sub(r"\.\s*$", "", article["title"])
        fields.append(("title", "{" + _escape_bibtex(title) + "}"))
    journal = article.get("journalInfo") or {}
    if journal.get("title"):
        fields.append(("journal", _escape_bibtex(journal["title"])))
    year = _year(article)
    if year != "n.d.":
        fields.append(("year", year))
    if journal.get("volume"):
        fields.append(("volume", _escape_bibtex(journal["volume"])))
    if journal.get("issue"):
        fields.append(("number", _escape_bibtex(journal["issue"])))
    if journal.get("pages"):
        fields.append(("pages", _escape_bibtex(journal["pages"])))
    issn = journal.get("issn") or journal.get("eIssn")
    if issn:
        fields.append(("issn", _escape_bibtex(issn)))
    if article.get("doi"):
        fields.append(("doi", article["doi"]))
    fields.append(("pmid", article["pmid"]))
    if article.get("pmcId"):
        fields.append(("pmcid", article["pmcId"]))
    keywords = _keywords(article)
    if keywords:
        fields.append(("keywords", _escape_bibtex(", ".join(keywords))))
    width = max(len(name) for name, _ in fields)
    lines = ",\n".join(f"  {name.ljust(width)} = {{{value}}}" for name, value in fields)
    return f"@{entry_type}{{pmid{article['pmid']},\n{lines}\n}}"


def _format_ris(article):
    ref_type = _first_mapped(article.get("publicationTypes"), RIS_REFERENCE_TYPE, "JOUR")
    lines = [f"TY  - {ref_type}"]

    def tag(code, value):
        if value:
            lines.append(f"{code}  - {value}")

    for author in article.get("authors") or []:
        if author.get("collectiveName"):
            tag("AU", author["collectiveName"])
        else:
            last = author.get("lastName") or ""
            first = author.get("firstName") or ""
            if last or first:
                tag("AU", f"{last}, {first}" if first else last)
    tag("TI", article.get("title"))
    journal = article.get("journalInfo") or {}
    if journal.get("title"):
        tag("JF", journal["title"])
    if journal.get("isoAbbreviation"):
        tag("JO", journal["isoAbbreviation"])
    year = _year(article)
    if year != "n.d.":
        tag("PY", year)
    tag("VL", journal.get("volume"))
    tag("IS", journal.get("issue"))
    if journal.get("pages"):
        pages = _split_pages(journal["pages"])
        tag("SP", pages.get("start"))
        tag("EP", pages.get("end"))
    tag("SN", journal.get("issn") or journal.get("eIssn"))
    tag("DO", article.get("doi"))
    tag("AN", article.get("pmid"))
    lines.append(f"UR  - https://pubmed.ncbi.nlm.nih.gov/{article.get('pmid')}/")
    if article.get("pmcId"):
        lines.append(f"UR  - https://pmc.ncbi.nlm.nih.gov/articles/{article['pmcId']}/")
    for keyword in _keywords(article):
        tag("KW", keyword)
    if article.get("abstractText"):
        tag("AB", _collapse(article["abstractText"]))
    lines.append("ER  - ")
    return "\n".join(lines)


FORMATTERS = {"apa": _format_apa, "mla": _format_mla, "bibtex": _format_bibtex, "ris": _format_ris}


# --- Domain validation ---------------------------------------------------------------------
def _require_pmid(value):
    pmid = str(value).strip()
    if not PMID_RE.match(pmid):
        raise ValueError(f"Invalid PMID: {value}. PMIDs are numeric (e.g. 12345678); use "
                         "pubmed_convert_ids to translate a DOI or PMCID first.")
    return pmid


def _require_pmcid(value):
    match = PMCID_RE.match(str(value).strip())
    if not match:
        raise ValueError(f"Invalid PMC ID: {value}. Expected a PMCID such as PMC1234567.")
    return match.group(1)


def _require_range(value, low, high, name):
    if value < low or value > high:
        raise ValueError(f"{name} must be between {low} and {high}")


def _require_choice(value, choices, name):
    if value not in choices:
        raise ValueError(f"{name} must be one of: {', '.join(choices)}")
    return value


def _filter_phrases(values, name):
    _require_range(len(values), 1, 50, name)
    phrases = [_phrase(_clean(value)) for value in values]
    if any(not value for value in phrases):
        raise ValueError(f"{name} must not contain empty values")
    return phrases


def _search_notice(total, pmid_count, offset, has_filters):
    if total == 0:
        return FILTERED_NOTICE if has_filters else NO_RESULT_NOTICE
    if pmid_count == 0:
        if offset > 0 and offset >= total:
            return (f"Offset {offset} exceeds totalFound ({total}). Reset offset to 0 or reduce it "
                    f"below {total} to page through results.")
        return (f"NCBI returned no IDs on this page although totalFound is {total} "
                f"(offset {offset}). Retry the same offset or reduce it.")
    return None


def _surname(name):
    parts = name.strip().split()
    return parts[0].lower() if parts else ""


def _author_surnames(authors):
    return [value for value in (_surname(part) for part in authors.split(", "))
            if value and value != "et"]


# --- Tools ---------------------------------------------------------------------------------
@mcp.tool()
def pubmed_search_articles(
    query: str,
    max_results: int = 20,
    offset: int = 0,
    sort: str = "relevance",
    min_date: str | None = None,
    max_date: str | None = None,
    date_type: str = "pdat",
    publication_types: list[str] | None = None,
    author: str | None = None,
    journal: str | None = None,
    mesh_terms: list[str] | None = None,
    language: str | None = None,
    has_abstract: bool | None = None,
    free_full_text: bool | None = None,
    species: str | None = None,
    summary_count: int = 5,
) -> str:
    """Search PubMed and return PMIDs plus optional brief summaries. Filters are appended to the
    query in this order: date range (min_date and max_date together, e.g. "2020-01" or "2020"),
    publication types, author, journal, MeSH terms, language, has_abstract, free_full_text,
    species. Returns query, effectiveQuery (with every filter applied), appliedFilters, totalFound
    (full match count), offset, pmids, summaries (pmid, title, authors, source, pubDate, doi,
    pmcId, pmcUrl, pubmedUrl), searchUrl and an optional notice when the page is empty or the
    offset overshot. summary_count (0-50, default 5) requests that many brief summaries; pass 0
    to return PMIDs only (skips the extra summary request)."""
    def run():
        _require_range(max_results, 1, 1000, "max_results")
        _require_range(summary_count, 0, 50, "summary_count")
        if offset < 0:
            raise ValueError("offset must be at least 0")
        _require_choice(sort, SORTS, "sort")
        _require_choice(date_type, DATE_TYPES, "date_type")
        if species:
            _require_choice(species, SPECIES, "species")
        for value in (min_date, max_date):
            if value is not None and not DATE_RE.match(value):
                raise ValueError(f"Invalid date: {value}. Use YYYY, YYYY/MM, YYYY/MM/DD or empty.")

        effective = _clean(query)
        if not effective:
            raise ValueError("query must not be empty")
        applied = {}
        if min_date and max_date:
            low = min_date.strip().replace("-", "/").replace(".", "/")
            high = max_date.strip().replace("-", "/").replace(".", "/")
            applied["dateRange"] = {"minDate": low, "maxDate": high, "dateType": date_type}
            effective += f" AND ({low}[{date_type}] : {high}[{date_type}])"
        if publication_types:
            types = _filter_phrases(publication_types, "publication_types")
            applied["publicationTypes"] = types
            effective += " AND (" + " OR ".join(f'"{value}"[Publication Type]' for value in types) + ")"
        if author:
            value = _phrase(_clean(author))
            if not value:
                raise ValueError("author must not contain empty values")
            applied["author"] = value
            effective += f' AND "{value}"[Author]'
        if journal:
            value = _phrase(_clean(journal))
            if not value:
                raise ValueError("journal must not contain empty values")
            applied["journal"] = value
            effective += f' AND "{value}"[Journal]'
        if mesh_terms:
            terms = _filter_phrases(mesh_terms, "mesh_terms")
            applied["meshTerms"] = terms
            effective += " AND (" + " AND ".join(f'"{value}"[MeSH Terms]' for value in terms) + ")"
        if language:
            value = _phrase(_clean(language))
            if not value:
                raise ValueError("language must not contain empty values")
            applied["language"] = value
            effective += f' AND "{value}"[Language]'
        if has_abstract:
            applied["hasAbstract"] = True
            effective += " AND hasabstract[text word]"
        if free_full_text:
            applied["freeFullText"] = True
            effective += " AND free full text[filter]"
        if species:
            applied["species"] = species
            effective += f" AND {species}[MeSH Terms]"

        result = _esearch({"db": "pubmed", "term": effective, "retmax": max_results,
                           "retstart": offset, "sort": SORT_PARAM.get(sort, sort),
                           "usehistory": "y" if summary_count > 0 else None})
        pmids = result["idList"]
        summaries = []
        if summary_count > 0 and pmids:
            params = {"db": "pubmed", "version": "2.0", "retmode": "xml"}
            if result["webEnv"] and result["queryKey"]:
                params.update({"WebEnv": result["webEnv"], "query_key": result["queryKey"],
                               "retmax": min(summary_count, len(pmids)), "retstart": offset})
            else:
                params["id"] = ",".join(pmids[:summary_count])
            for summary in _esummary(params):
                entry = _compact({key: summary.get(key) for key in
                                  ("pmid", "title", "authors", "source", "pubDate", "doi",
                                   "pmcId")})
                if entry.get("pmcId"):
                    entry["pmcUrl"] = (f"https://www.ncbi.nlm.nih.gov/pmc/articles/"
                                       f"{entry['pmcId']}/")
                entry["pubmedUrl"] = f"https://pubmed.ncbi.nlm.nih.gov/{entry.get('pmid')}/"
                summaries.append(entry)
        notice = _search_notice(result["count"], len(pmids), offset, bool(applied))
        payload = {
            "query": query,
            "effectiveQuery": effective,
            "appliedFilters": applied,
            "totalFound": result["count"],
            "offset": offset,
            "pmids": pmids,
            "summaries": summaries,
            "searchUrl": f"https://pubmed.ncbi.nlm.nih.gov/?term={_quoted(effective)}",
        }
        if notice:
            payload["notice"] = notice
        return payload
    return _respond(run)


@mcp.tool()
def pubmed_fetch_articles(pmids: list[str], include_mesh: bool = True,
                          include_grants: bool = False) -> str:
    """Fetch full PubMed records for 1-200 PMIDs. Each article carries pmid, title, abstractText,
    affiliations, authors (lastName, firstName, initials, orcid, affiliationIndices), journalInfo,
    publicationTypes, keywords, meshTerms (unless include_mesh is false), grantList (when
    include_grants is true), doi, pmcId, articleDates, pubmedUrl and pmcUrl. PMIDs upstream could
    not resolve are listed in unavailablePmids."""
    def run():
        _require_range(len(pmids), 1, 200, "pmids")
        ids = [_require_pmid(value) for value in pmids]
        root = _eutils("efetch", {"db": "pubmed", "id": ",".join(ids), "retmode": "xml"},
                       use_post=len(ids) >= 100)
        _require_root(root, "PubmedArticleSet", "EFetch")
        articles = []
        for node in root.findall("PubmedArticle"):
            if node.find("MedlineCitation") is None:
                continue
            record = _article(node, include_mesh, include_grants)
            record["pubmedUrl"] = f"https://pubmed.ncbi.nlm.nih.gov/{record['pmid']}/"
            if record.get("pmcId"):
                record["pmcUrl"] = (f"https://www.ncbi.nlm.nih.gov/pmc/articles/"
                                    f"{record['pmcId']}/")
            articles.append(record)
        payload = {"articles": articles, "totalReturned": len(articles)}
        returned = {record["pmid"] for record in articles}
        missing = [pmid for pmid in ids if pmid not in returned]
        if missing:
            payload["unavailablePmids"] = missing
        return payload
    return _respond(run)


@mcp.tool()
def pubmed_fetch_fulltext(
    pmcids: list[str] | None = None,
    pmids: list[str] | None = None,
    include_references: bool = False,
    max_sections: int | None = None,
    sections: list[str] | None = None,
    compact_authors: bool = False,
) -> str:
    """Fetch PMC full text as structured sections. Give exactly one of pmcids or pmids (1-10 each);
    pmids are converted to PMC IDs first. Each article carries pmcId, pmid, doi, title, authors,
    affiliations, journal, publicationDate, abstract, keywords, sections (title, label, text,
    subsections) and pmcUrl, plus references when include_references is true. sections filters by
    section title (case-insensitive substring) and max_sections (1-50) truncates. compact_authors
    (default false) returns authors as a brief string (first 3 names then "et al.", as in search
    summaries) instead of per-author objects. Section text is capped to a 200,000-character
    per-response budget, with a notice when content is cut. Articles missing from PMC are
    reported in unavailablePmcIds; PMIDs without a PMC copy are reported in unavailable with the
    reason and, when an open-access copy exists, its sourceUrl."""
    def run():
        if bool(pmcids) == bool(pmids):
            raise ValueError("Provide exactly one of pmcids or pmids.")
        if max_sections is not None:
            _require_range(max_sections, 1, 50, "max_sections")

        pmc_ids, candidates, seen = [], [], set()
        if pmids:
            _require_range(len(pmids), 1, 10, "pmids")
            requested = [_require_pmid(value) for value in pmids]
            for record in _id_convert(requested, "pmid"):
                pmid = str(record.get("pmid")) if record.get("pmid") is not None else None
                if not pmid:
                    continue
                seen.add(pmid)
                if record.get("pmcid"):
                    pmc_ids.append(str(record["pmcid"]).upper().removeprefix("PMC"))
                else:
                    entry = {"pmid": pmid}
                    if record.get("doi"):
                        entry["doi"] = str(record["doi"])
                    candidates.append(entry)
            for pmid in requested:
                if pmid not in seen:
                    candidates.append({"pmid": pmid})
        else:
            _require_range(len(pmcids), 1, 10, "pmcids")
            pmc_ids = [_require_pmcid(value) for value in pmcids]

        articles = []
        remaining_chars = FULLTEXT_CHAR_BUDGET
        truncated = False
        if pmc_ids:
            root = _require_root(
                _eutils("efetch", {"db": "pmc", "id": ",".join(pmc_ids), "retmode": "xml"},
                        use_post=len(pmc_ids) > 5), "pmc-articleset", "PMC EFetch")
            for node in root.findall("article"):
                record = _pmc_article(node)
                if compact_authors and record.get("authors"):
                    names = [(author["collectiveName"] if author.get("collectiveName") else
                              " ".join(part for part in (author.get("givenNames"),
                                                        author.get("lastName")) if part))
                             for author in record["authors"]]
                    record["authors"] = _format_esummary_authors([n for n in names if n])
                wanted = [value.lower() for value in sections] if sections else None
                if wanted:
                    record["sections"] = [section for section in record["sections"]
                                          if section.get("title")
                                          and any(value in section["title"].lower() for value in wanted)]
                if max_sections is not None:
                    record["sections"] = record["sections"][:max_sections]
                kept = []
                for section in record["sections"]:
                    if remaining_chars <= 0:
                        truncated = True
                        break
                    capped, used, cut = _cap_section(section, remaining_chars)
                    remaining_chars -= used
                    kept.append(capped)
                    if cut:
                        truncated = True
                        break
                if len(kept) < len(record["sections"]):
                    truncated = True
                record["sections"] = kept
                if not include_references:
                    record.pop("references", None)
                articles.append({"source": "pmc", **record})

        unavailable = []
        if candidates:
            if not CONTACT_EMAIL:
                unavailable.extend({"pmid": entry["pmid"], "reason": "no-pmc-fallback-disabled",
                                    "detail": "Article not in PMC and no contact email is configured"}
                                   for entry in candidates)
            else:
                backfilled = _backfill_dois(candidates)
                for entry in candidates:
                    pmid = entry["pmid"]
                    if not entry.get("doi"):
                        unavailable.append({"pmid": pmid, "reason": "no-doi" if backfilled
                                            else "doi-lookup-failed"})
                        continue
                    kind, payload = _unpaywall_resolve(entry["doi"])
                    if kind == "found":
                        # shortcut: no HTML/PDF text extractor is vendored, so the copy is reported
                        # instead of downloaded. Upgrade by vendoring one.
                        unavailable.append({
                            "pmid": pmid, "reason": "extraction-unsupported",
                            "detail": "Open-access copy found, but this build has no HTML/PDF text "
                                      "extractor; fetch sourceUrl directly.",
                            "sourceUrl": payload.get("url_for_pdf") or payload.get("url")})
                    elif kind == "no-oa":
                        unavailable.append({"pmid": pmid, "reason": "no-oa", "detail": payload})
                    else:
                        unavailable.append({"pmid": pmid, "reason": "service-error", "detail": payload})

        payload = {"articles": articles, "totalReturned": len(articles)}
        if truncated:
            payload["notice"] = (f"Full-text sections were truncated to the "
                                 f"{FULLTEXT_CHAR_BUDGET}-character response budget; use sections "
                                 f"or max_sections to narrow the request.")
        if unavailable:
            payload["unavailable"] = unavailable
        returned = {record["pmcId"] for record in articles if record.get("pmcId")}
        missing = [f"PMC{value}" for value in pmc_ids if f"PMC{value}" not in returned]
        if missing:
            payload["unavailablePmcIds"] = missing
        return payload
    return _respond(run)


def _backfill_dois(candidates):
    need = [entry["pmid"] for entry in candidates if not entry.get("doi")]
    if not need:
        return True
    try:
        root = _eutils("efetch", {"db": "pubmed", "id": ",".join(need), "retmode": "xml"},
                       use_post=len(need) >= 100)
    except HttpError:
        return False
    _require_root(root, "PubmedArticleSet", "EFetch")
    by_pmid = {}
    for node in root.findall("PubmedArticle"):
        medline = node.find("MedlineCitation")
        if medline is None:
            continue
        record = _article(node, include_mesh=False)
        if record["pmid"] and record.get("doi"):
            by_pmid[record["pmid"]] = record["doi"]
    for entry in candidates:
        if not entry.get("doi") and by_pmid.get(entry["pmid"]):
            entry["doi"] = by_pmid[entry["pmid"]]
    return True


@mcp.tool()
def pubmed_format_citations(pmids: list[str], format: str | list[str] = "apa") -> str:
    """Format 1-50 PMIDs as APA, MLA, BibTeX or RIS citations. format accepts one style or a list;
    each result carries pmid, title and a citations object keyed by style. PMIDs upstream could not
    resolve are listed in unavailablePmids."""
    def run():
        _require_range(len(pmids), 1, 50, "pmids")
        ids = [_require_pmid(value) for value in pmids]
        styles = [format] if isinstance(format, str) else list(format)
        if not styles:
            raise ValueError("format must name at least one style")
        for style in styles:
            _require_choice(style, CITATION_STYLES, "format")
        root = _require_root(
            _eutils("efetch", {"db": "pubmed", "id": ",".join(ids), "retmode": "xml"},
                    use_post=len(ids) >= 25), "PubmedArticleSet", "EFetch")
        citations, returned = [], set()
        for node in root.findall("PubmedArticle"):
            if node.find("MedlineCitation") is None:
                continue
            record = _article(node)
            returned.add(record["pmid"])
            citations.append({"pmid": record["pmid"], "title": record["title"],
                              "citations": {style: FORMATTERS[style](record) for style in styles}})
        payload = {"citations": citations, "totalSubmitted": len(ids),
                   "totalFormatted": len(citations)}
        missing = [pmid for pmid in ids if pmid not in returned]
        if missing:
            payload["unavailablePmids"] = missing
        return payload
    return _respond(run)


@mcp.tool()
def pubmed_find_related(pmid: str, relationship: str = "similar", max_results: int = 10) -> str:
    """Find articles related to one PMID: similar (score-ranked), cited_by (papers citing it) or
    references (its reference list, which requires a PMC-indexed source). Returns sourcePmid,
    relationship, articles (pmid, title, authors, source, pubDate, score), totalFound (before
    truncation to max_results, 1-50) and an optional notice when references could not be resolved."""
    def run():
        source = _require_pmid(pmid)
        _require_choice(relationship, RELATIONSHIPS, "relationship")
        _require_range(max_results, 1, 50, "max_results")
        params = {"dbfrom": "pubmed", "db": "pubmed", "id": source, "retmode": "xml"}
        expected = "pubmed_pubmed"
        if relationship == "similar":
            params["cmd"] = "neighbor_score"
        else:
            params["cmd"] = "neighbor"
            expected = ("pubmed_pubmed_citedin" if relationship == "cited_by"
                        else "pubmed_pubmed_refs")
            params["linkname"] = expected
        root = _require_root(_eutils("elink", params), "eLinkResult", "ELink")
        link_set = root.find("LinkSet")
        databases = link_set.findall("LinkSetDb") if link_set is not None else []
        target = next((db for db in databases if _own(db.find("LinkName")) == expected),
                      databases[0] if databases else None)
        found = []
        for link in target.findall("Link") if target is not None else []:
            identifier = _own(link.find("Id"))
            if not identifier or identifier == source or identifier == "0":
                continue
            entry = {"pmid": identifier}
            score = _own(link.find("Score"))
            if score:
                entry["score"] = float(score)
            found.append(entry)
        total_found = len(found)
        if not found:
            payload = {"sourcePmid": source, "relationship": relationship, "articles": [],
                       "totalFound": 0}
            if relationship == "references":
                try:
                    summaries = _esummary({"db": "pubmed", "id": source})
                except HttpError:
                    summaries = None
                pmc_id = summaries[0].get("pmcId") if summaries else None
                if summaries is None:
                    payload["notice"] = (
                        f"NCBI esummary failed, so whether PMID {source} is indexed in PMC is "
                        f"unknown; references are unavailable. Use pubmed_fetch_articles to "
                        f"inspect the article record, or try relationship: \"similar\" / \"cited_by\".")
                else:
                    payload["notice"] = (
                        f"No reference list found in PMC for PMID {source} (PMCID {pmc_id})." if pmc_id
                        else f"Reference lists require the source article to be indexed in PMC. PMID "
                             f"{source} has no PMCID — references unavailable. Use "
                             f"pubmed_fetch_articles to inspect the article record, or try "
                             f"relationship: \"similar\" / \"cited_by\".")
            return payload
        if all("score" in entry for entry in found):
            found.sort(key=lambda entry: -entry["score"])
        top = found[:max_results]
        by_pmid = {summary["pmid"]: summary
                   for summary in _esummary({"db": "pubmed",
                                             "id": ",".join(entry["pmid"] for entry in top)})}
        articles = []
        for entry in top:
            summary = by_pmid.get(entry["pmid"], {})
            record = {"pmid": entry["pmid"]}
            for key in ("title", "authors", "source", "pubDate"):
                if summary.get(key):
                    record[key] = summary[key]
            if "score" in entry:
                record["score"] = entry["score"]
            articles.append(record)
        return {"sourcePmid": source, "relationship": relationship, "articles": articles,
                "totalFound": total_found}
    return _respond(run)


@mcp.tool()
def pubmed_spell_check(query: str) -> str:
    """Ask NCBI for a spelling correction of a PubMed query. Returns original, corrected (equal to
    original when there is no suggestion) and hasSuggestion."""
    def run():
        term = _clean(query)
        if len(term) < 2:
            raise ValueError("query must be at least 2 characters")
        result = _require_root(_eutils("espell", {"db": "pubmed", "term": term}), "eSpellResult",
                               "ESpell")
        query_node = result.find("Query")
        original = _s(query_node) if query_node is not None else term
        corrected = _s(result.find("CorrectedQuery"))
        return {"original": original, "corrected": corrected or original,
                "hasSuggestion": bool(corrected) and corrected != original}
    return _respond(run)


@mcp.tool()
def pubmed_lookup_mesh(query: str, max_results: int = 10, include_details: bool = True) -> str:
    """Look up MeSH descriptors by name. An exact-heading search runs alongside the broad one and
    its hits rank first. Returns query, results (meshId, name, plus scopeNote, entryTerms and
    treeNumbers when include_details is true) and an optional notice when nothing matched."""
    def run():
        term = _clean(query)
        if not term:
            raise ValueError("query must not be empty")
        _require_range(max_results, 1, 50, "max_results")
        broad = _esearch({"db": "mesh", "term": term, "retmax": max_results})
        ids = list(broad["idList"])
        if "[" not in term:
            exact = _esearch({"db": "mesh", "term": f"{term}[MH]", "retmax": 1})
            ids = [value for value in exact["idList"] if value not in ids] + ids
        ids = ids[:max_results]
        if not ids:
            return {"query": query, "results": [], "notice": MESH_EMPTY_NOTICE.format(query=query)}
        root = _eutils("esummary", {"db": "mesh", "id": ",".join(ids)})
        docs = root.findall("DocSum")
        if not docs:
            return {"query": query, "results": [],
                    "notice": (f"NCBI returned no MeSH summaries for query {query!r} although "
                               f"its search matched {len(ids)} descriptor id(s); try again.")}
        results = []
        for doc in docs:
            items = doc.findall("Item")
            mesh_id = _own(doc.find("Id"))
            terms_item = next((node for node in items if node.get("Name") == "DS_MeshTerms"), None)
            record = {"meshId": mesh_id, "name": _item_text(terms_item) or mesh_id}
            if include_details:
                scope = next((node for node in items if node.get("Name") == "DS_ScopeNote"), None)
                if _item_text(scope):
                    record["scopeNote"] = _item_text(scope)
                entry_terms = [value for value in
                               (_own(node) for node in
                                (terms_item.findall("Item") if terms_item is not None else []))
                               if value]
                if entry_terms:
                    record["entryTerms"] = entry_terms
                tree_numbers = _tree_numbers(items)
                if tree_numbers:
                    record["treeNumbers"] = tree_numbers
            results.append(record)
        results.sort(key=lambda record: 0 if record["name"].lower() == term.lower() else 1)
        return {"query": query, "results": results}
    return _respond(run)


def _item_text(item):
    if item is None:
        return ""
    direct = _own(item)
    if direct:
        return direct
    children = item.findall("Item")
    return _own(children[0]) if children else ""


def _tree_numbers(items):
    index = next((node for node in items if node.get("Name") == "DS_IdxLinks"), None)
    numbers = []
    for structure in index.findall("Item") if index is not None else []:
        tree = next((node for node in structure.findall("Item") if node.get("Name") == "TreeNum"),
                    None)
        if tree is not None and _own(tree):
            numbers.append(_own(tree))
    return numbers


@mcp.tool()
def pubmed_lookup_citation(citations: list[Citation]) -> str:
    """Resolve partial bibliographic references to PMIDs with NCBI ECitMatch, then verify the match
    against ESummary. Each citation needs at least one of journal, year, volume, first_page or
    author_name; more fields match more reliably, and key labels the result (defaults to its
    position). Returns results (key, matched, status matched|ambiguous|not_found, pmid, detail,
    candidatePmids, matchedFirstAuthor, warnings with code author_mismatch|year_mismatch),
    totalMatched, totalSubmitted and totalWarnings."""
    def run():
        _require_range(len(citations), 1, 25, "citations")
        prepared, seen_keys = [], set()
        for index, citation in enumerate(citations):
            if not (citation.journal or citation.year or citation.volume or citation.first_page
                    or citation.author_name):
                raise ValueError("Each citation must include at least one bibliographic field "
                                 "(journal, year, volume, first_page, or author_name).")
            key = citation.key if citation.key is not None else str(index + 1)
            if not key.strip():
                raise ValueError("citation key must not be empty")
            if key in seen_keys:
                raise ValueError(f"Duplicate citation key: {key!r}; give each citation a unique key")
            seen_keys.add(key)
            # ECitMatch is pipe-delimited with CR records: a delimiter inside a field shifts every
            # later field and mislabels the result, so refuse rather than match the wrong paper.
            for name, value in (("journal", citation.journal), ("year", citation.year),
                                ("volume", citation.volume), ("first_page", citation.first_page),
                                ("author_name", citation.author_name), ("key", key)):
                if value is not None and any(ch in str(value) for ch in "|\r\n"):
                    raise ValueError(f"citation field {name!r} must not contain '|' or a line break")
            prepared.append((citation, key))
        bdata = "\r".join(
            f"{citation.journal or ''}|{citation.year or ''}|{citation.volume or ''}|"
            f"{citation.first_page or ''}|{citation.author_name or ''}|{key}|"
            for citation, key in prepared)
        text = _eutils("ecitmatch.cgi", {"db": "pubmed", "retmode": "xml", "bdata": bdata},
                       parse="text")
        matched = []
        for line in re.split(r"[\r\n]+", text):
            if not line.strip():
                continue
            parts = line.split("|")
            key = parts[5] if len(parts) > 5 else ""
            outcome = parts[6].strip() if len(parts) > 6 else ""
            if outcome.isdigit():
                entry = {"key": key, "matched": True, "pmid": outcome, "status": "matched"}
            elif outcome.upper().startswith("AMBIGUOUS"):
                candidates = [value for value in outcome.split()[1:] if value]
                entry = {"key": key, "matched": False, "pmid": None, "status": "ambiguous",
                         "detail": outcome}
                if candidates:
                    entry["candidatePmids"] = candidates
            else:
                entry = {"key": key, "matched": False, "pmid": None, "status": "not_found"}
                if outcome:
                    entry["detail"] = outcome
            matched.append(entry)
        by_key = {key: citation for citation, key in prepared}
        pmids = list({entry["pmid"] for entry in matched if entry["matched"] and entry["pmid"]})
        summaries = {}
        if pmids:
            for summary in _esummary({"db": "pubmed", "id": ",".join(pmids)}):
                summaries[summary["pmid"]] = summary
        results = []
        for entry in matched:
            record = {key: value for key, value in entry.items() if value is not None}
            if not entry["matched"]:
                record.pop("pmid", None)
                results.append(record)
                continue
            summary = summaries.get(entry["pmid"])
            if not summary:
                results.append(record)
                continue
            citation = by_key.get(entry["key"])
            warnings = []
            authors = summary.get("authors")
            if authors:
                first_author = authors.split(", ")[0].strip()
                if first_author and first_author != "et al.":
                    record["matchedFirstAuthor"] = first_author
                queried = citation.author_name if citation else None
                if queried and _surname(queried) not in _author_surnames(authors):
                    warnings.append({
                        "code": "author_mismatch",
                        "message": (f'Queried author "{queried}" not found in matched article '
                                    f"authors ({authors}). ECitMatch weights journal+volume+page "
                                    "and may return a PMID whose authors disagree with the query — "
                                    "verify before using this PMID.")})
            queried_year = citation.year if citation else None
            if queried_year and summary.get("pubDate"):
                matched_year = summary["pubDate"][:4]
                if matched_year.isdigit() and matched_year != queried_year.strip():
                    warnings.append({
                        "code": "year_mismatch",
                        "message": (f'Queried year "{queried_year}" does not match matched article '
                                    f'year "{matched_year}" (pubDate {summary["pubDate"]}). '
                                    "ECitMatch tolerates year disagreement — verify before using "
                                    "this PMID.")})
            if warnings:
                record["warnings"] = warnings
            results.append(record)
        return {"results": results,
                "totalMatched": sum(1 for entry in results if entry["matched"]),
                "totalSubmitted": len(prepared),
                "totalWarnings": sum(1 for entry in results if entry.get("warnings"))}
    return _respond(run)


@mcp.tool()
def pubmed_convert_ids(ids: list[str], id_type: str) -> str:
    """Convert between PMC IDs, PMIDs and DOIs with the NCBI ID Converter (1-50 ids). Returns
    records (requestedId, pmid, pmcid, doi, errmsg), totalConverted and totalSubmitted. An id the
    converter does not know carries errmsg instead of silently dropping out of the result."""
    def run():
        _require_range(len(ids), 1, 50, "ids")
        _require_choice(id_type, ID_TYPES, "id_type")
        records = []
        for raw in _id_convert([str(value) for value in ids], id_type):
            record = {"requestedId": str(raw.get("requested-id") or "")}
            for name in ("pmid", "pmcid", "doi"):
                if raw.get(name) is not None:
                    record[name] = str(raw[name])
            if raw.get("errmsg") is not None:
                message = str(raw["errmsg"])
                record["errmsg"] = (PMC_NOT_FOUND_REWRITE if PMC_NOT_FOUND_RE.match(message)
                                    else message)
            records.append(record)
        return {"records": records,
                "totalConverted": sum(1 for record in records if "errmsg" not in record),
                "totalSubmitted": len(ids)}
    return _respond(run)


if __name__ == "__main__":
    mcp.run()
