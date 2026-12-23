"""Payload and fidelity contract for the 9 PubMed tools.

Lands spec quirks 1 (GET→POST at 2000 encoded characters and at each forced id threshold), 2 (a
200 OK carrying <ERROR> or an HTML body is a retried failure, while PMC's lowercase <error> is
data) and 3 (transport-owned NCBI spacing, the 7-attempt ladder and the 60s budget), plus the
per-tool payload projections.
Run: python -m unittest tests.test_pubmed_payloads -v   (vendored CPython 3.12)
"""
import json
import unittest
import urllib.parse
from unittest import mock

from tests import http_fakes
from tests.http_fakes import FakeResponse, http_error

import academic_http
import pubmed_mcp_server as pm


ESEARCH = """<eSearchResult><Count>120</Count><RetMax>2</RetMax><RetStart>0</RetStart>
<IdList><Id>111</Id><Id>222</Id></IdList><QueryTranslation>graphene</QueryTranslation>
<WebEnv>NCID_1</WebEnv><QueryKey>1</QueryKey></eSearchResult>"""

ESUMMARY_V2 = """<eSummaryResult><DocumentSummarySet>
<DocumentSummary uid="111"><Id>111</Id><Title>Graphene</Title><Source>Nature</Source>
<PubDate>2013 Jan 15</PubDate><EPubDate>2013 Jan 10</EPubDate>
<Authors><Author><Name>Ada One</Name></Author><Author><Name>Bo Two</Name></Author>
<Author><Name>Cy Three</Name></Author><Author><Name>Di Four</Name></Author></Authors>
<ArticleIds><ArticleId><IdType>doi</IdType><IdTypeN>3</IdTypeN>
<Value>10.1038/nature12373</Value></ArticleId>
<ArticleId><IdType>pmc</IdType><IdTypeN>8</IdTypeN><Value>PMC9999999</Value></ArticleId>
<ArticleId><IdType>pubmed</IdType><IdTypeN>1</IdTypeN><Value>111</Value></ArticleId></ArticleIds>
</DocumentSummary></DocumentSummarySet></eSummaryResult>"""

OLD_DOCSUM = """<eSummaryResult><DocSum><Id>111</Id>
<Item Name="Title" Type="String">Graphene</Item>
<Item Name="AuthorList" Type="List"><Item Name="Author" Type="String">One A</Item>
<Item Name="Author" Type="String">Two B</Item></Item>
<Item Name="Source" Type="String">Nature</Item>
<Item Name="PubDate" Type="Date">2013 Jan 15</Item>
<Item Name="ArticleIds" Type="List"><Item Name="pubmed" Type="String">111</Item>
<Item Name="doi" Type="String">10.1038/nature12373</Item>
<Item Name="pmc" Type="String">PMC9999999</Item></Item>
<Item Name="DOI" Type="String">10.1038/nature12373</Item>
</DocSum></eSummaryResult>"""

ARTICLE = """<PubmedArticleSet><PubmedArticle>
<MedlineCitation Status="MEDLINE"><PMID Version="1">111</PMID>
<Article PubModel="Print">
<ArticleTitle>Graphene <sup>2</sup> films</ArticleTitle>
<Abstract><AbstractText Label="BACKGROUND">Background text.</AbstractText>
<AbstractText Label="RESULTS">Result text.</AbstractText></Abstract>
<AuthorList CompleteYN="Y">
<Author ValidYN="Y"><LastName>One</LastName><ForeName>Ada</ForeName><Initials>A</Initials>
<AffiliationInfo><Affiliation>Uni A</Affiliation></AffiliationInfo>
<Identifier Source="ORCID">https://orcid.org/0000-0001</Identifier></Author>
<Author ValidYN="Y"><CollectiveName>The Consortium</CollectiveName></Author></AuthorList>
<Journal><ISSN IssnType="Electronic">1234-5678</ISSN>
<JournalIssue CitedMedium="Internet"><Volume>12</Volume><Issue>3</Issue>
<PubDate><Year>2013</Year><Month>Jan</Month><Day>15</Day></PubDate></JournalIssue>
<Title>Nature</Title><ISOAbbreviation>Nature</ISOAbbreviation></Journal>
<Pagination><MedlinePgn>737-8</MedlinePgn></Pagination>
<PublicationTypeList><PublicationType>Journal Article</PublicationType></PublicationTypeList>
<KeywordList Owner="NOTNLM"><Keyword>graphene</Keyword></KeywordList>
<GrantList CompleteYN="Y"><Grant><GrantID>R01</GrantID><Agency>NIH</Agency></Grant></GrantList>
<ELocationID EIdType="doi" ValidYN="Y">10.1038/nature12373</ELocationID>
</Article>
<MeshHeadingList><MeshHeading MajorTopicYN="N">
<DescriptorName UI="D01" MajorTopicYN="Y">Graphite</DescriptorName>
<QualifierName UI="Q1" MajorTopicYN="N">chemistry</QualifierName></MeshHeading></MeshHeadingList>
</MedlineCitation>
<PubmedData><ArticleIdList><ArticleId IdType="pubmed">111</ArticleId>
<ArticleId IdType="pmc">PMC9999999</ArticleId></ArticleIdList></PubmedData>
</PubmedArticle></PubmedArticleSet>"""

PMC_ARTICLESET = """<pmc-articleset><article article-type="research-article">
<front><journal-meta><journal-title-group><journal-title>Nature</journal-title></journal-title-group>
<issn>1234-5678</issn></journal-meta>
<article-meta><article-id pub-id-type="pmcid">9999999</article-id>
<article-id pub-id-type="pmid">111</article-id>
<article-id pub-id-type="doi">10.1038/nature12373</article-id>
<title-group><article-title>Graphene films</article-title></title-group>
<contrib-group><contrib contrib-type="author"><name><surname>One</surname>
<given-names>Ada</given-names></name></contrib><contrib><collab>The Consortium</collab></contrib>
</contrib-group>
<aff>Uni A</aff>
<pub-date pub-type="epub"><day>10</day><month>1</month><year>2013</year></pub-date>
<volume>12</volume><issue>3</issue><fpage>737</fpage><lpage>748</lpage>
<abstract><sec><title>Background</title><p>Intro text.</p></sec></abstract>
<kwd-group><kwd>graphene</kwd></kwd-group>
</article-meta></front>
<body><sec><title>Introduction</title><label>1</label><p>First para.</p><p>Second para.</p>
<sec><title>Sub</title><p>Sub para.</p></sec></sec>
<p>Loose para.</p>
<sec><title>Errors</title><p>Reported <error id="e1">note</error> inline.</p></sec></body>
<back><ref-list><ref id="r1"><label>1</label>
<mixed-citation>One A. Nature. 2013.</mixed-citation></ref></ref-list></back>
</article></pmc-articleset>"""

ELINK = """<eLinkResult><LinkSet><IdList><Id>111</Id></IdList>
<LinkSetDb><LinkName>pubmed_pubmed</LinkName>
<Link><Id>222</Id><Score>10</Score></Link><Link><Id>111</Id><Score>9</Score></Link>
<Link><Id>0</Id><Score>1</Score></Link><Link><Id>333</Id><Score>20</Score></Link>
</LinkSetDb></LinkSet></eLinkResult>"""

MESH_DOCSUM = """<eSummaryResult>
<DocSum><Id>68000001</Id>
<Item Name="DS_MeshTerms" Type="List"><Item Name="DS_MeshTerm" Type="String">Graphite</Item>
<Item Name="DS_MeshTerm" Type="String">Graphene</Item></Item>
<Item Name="DS_ScopeNote" Type="String">A scope note.</Item>
<Item Name="DS_IdxLinks" Type="List"><Item Name="DS_IdxLink" Type="List">
<Item Name="TreeNum" Type="String">D01.268.150</Item></Item></Item>
</DocSum>
<DocSum><Id>68000002</Id>
<Item Name="DS_MeshTerms" Type="List"><Item Name="DS_MeshTerm" Type="String">Other</Item></Item>
</DocSum></eSummaryResult>"""

IDCONV = {"status": "ok", "records": [
    {"requested-id": "111", "pmid": "111", "pmcid": "PMC9999999", "doi": "10.1038/nature12373"},
    {"requested-id": "222", "errmsg": "identifier not found in pmc"}]}

UNPAYWALL = {"is_oa": True, "best_oa_location": {"url": "https://example.org/a",
                                                "url_for_pdf": "https://example.org/a.pdf"}}


def call(script, fn, *args, **kwargs):
    """Like http_fakes.call_json, but keeps the Request so method and body stay observable."""
    calls = []

    def fake(req, timeout=None):
        calls.append({"url": req.full_url, "method": req.get_method(), "data": req.data,
                      "headers": {k.lower(): v for k, v in req.headers.items()}})
        item = script[min(len(calls) - 1, len(script) - 1)]
        if isinstance(item, Exception):
            http_fakes.raise_outcome(item)
        return item

    with mock.patch("urllib.request.urlopen", fake), mock.patch("time.sleep") as slept:
        raw = fn(*args, **kwargs)
    return json.loads(raw), calls, slept


def query_of(calls, index=0):
    return urllib.parse.parse_qs(urllib.parse.urlparse(calls[index]["url"]).query,
                                 keep_blank_values=True)


def body_of(calls, index=0):
    data = calls[index]["data"]
    text = data.decode("utf-8") if isinstance(data, bytes) else data
    return urllib.parse.parse_qs(text, keep_blank_values=True)


def path_of(calls, index=0):
    return urllib.parse.urlparse(calls[index]["url"]).path


class Base(unittest.TestCase):
    def setUp(self):
        # The per-host gate is process state; without this a later test inherits an earlier wait.
        academic_http._NEXT_ALLOWED.clear()


class PostSwitching(Base):
    """Quirk 1: the encoded-length threshold and every forced id threshold."""

    def test_short_query_stays_a_get(self):
        _, calls, _ = call([FakeResponse(ESEARCH)], pm.pubmed_search_articles, "graphene")
        self.assertEqual(calls[0]["method"], "GET")
        self.assertIsNone(calls[0]["data"])
        self.assertEqual(query_of(calls)["term"], ["graphene"])
        self.assertEqual(calls[0]["headers"]["accept"], "*/*")

    def test_long_query_becomes_a_form_urlencoded_post_with_no_query_string(self):
        term = "graphene " * 300
        _, calls, _ = call([FakeResponse(ESEARCH)], pm.pubmed_search_articles, term)
        self.assertEqual(calls[0]["method"], "POST")
        self.assertEqual(urllib.parse.urlparse(calls[0]["url"]).query, "")
        self.assertEqual(calls[0]["headers"]["content-type"], "application/x-www-form-urlencoded")
        self.assertEqual(body_of(calls)["term"], [term.strip()])
        self.assertEqual(body_of(calls)["db"], ["pubmed"])
        self.assertEqual(path_of(calls), "/entrez/eutils/esearch.fcgi")

    def test_tool_and_email_precede_the_parameters(self):
        _, calls, _ = call([FakeResponse(ESEARCH)], pm.pubmed_search_articles, "graphene")
        raw = urllib.parse.urlparse(calls[0]["url"]).query
        self.assertTrue(raw.startswith("tool=academic-research-mcp&email="))
        self.assertLess(raw.index("db=pubmed"), raw.index("term=graphene"))

    def test_api_key_is_appended_only_when_configured(self):
        with mock.patch.dict("os.environ", {"NCBI_API_KEY": "test-ncbi-key"}):
            _, calls, _ = call([FakeResponse(ESEARCH)], pm.pubmed_search_articles, "graphene")
        self.assertEqual(query_of(calls)["api_key"], ["test-ncbi-key"])

    def test_fetch_articles_switches_to_post_at_100_ids(self):
        _, calls, _ = call([FakeResponse(ARTICLE)], pm.pubmed_fetch_articles,
                           [str(value) for value in range(100)])
        self.assertEqual(calls[0]["method"], "POST")
        self.assertEqual(len(body_of(calls)["id"][0].split(",")), 100)

    def test_fetch_articles_stays_a_get_below_100_ids(self):
        _, calls, _ = call([FakeResponse(ARTICLE)], pm.pubmed_fetch_articles,
                           [str(value) for value in range(99)])
        self.assertEqual(calls[0]["method"], "GET")
        self.assertEqual(len(query_of(calls)["id"][0].split(",")), 99)

    def test_format_citations_switches_to_post_at_25_ids(self):
        _, calls, _ = call([FakeResponse(ARTICLE)], pm.pubmed_format_citations,
                           [str(value) for value in range(25)])
        self.assertEqual(calls[0]["method"], "POST")

    def test_pmc_efetch_posts_above_five_ids(self):
        ids = [f"PMC{value}" for value in range(1, 7)]
        _, calls, _ = call([FakeResponse(PMC_ARTICLESET)], pm.pubmed_fetch_fulltext, pmcids=ids)
        self.assertEqual(calls[0]["method"], "POST")
        self.assertEqual(path_of(calls), "/entrez/eutils/efetch.fcgi")
        _, calls, _ = call([FakeResponse(PMC_ARTICLESET)], pm.pubmed_fetch_fulltext,
                           pmcids=ids[:5])
        self.assertEqual(calls[0]["method"], "GET")

    def test_post_is_retried_because_it_is_declared_idempotent(self):
        payload, calls, _ = call([http_error(429, "slow down"), FakeResponse(ARTICLE)],
                                  pm.pubmed_fetch_articles, [str(value) for value in range(100)])
        self.assertEqual(len(calls), 2)
        self.assertEqual(payload["totalReturned"], 1)


class TwoHundredFailures(Base):
    """Quirk 2: a 200 OK that carries <ERROR> or an HTML body is a failure, and is retried."""

    def test_error_tag_in_a_200_body_is_retried_then_surfaced(self):
        script = FakeResponse("<eSearchResult><ERROR>Phrase not found</ERROR></eSearchResult>")
        payload, calls, _ = call([script], pm.pubmed_search_articles, "graphene")
        self.assertEqual(len(calls), 7)
        self.assertIn("NCBI API Error: Phrase not found", payload["error"])
        self.assertEqual(payload["status"], 200)
        self.assertTrue(payload["retryable"])

    def test_a_transient_error_body_recovers_on_the_next_attempt(self):
        script = [FakeResponse("<eSearchResult><ERROR>busy</ERROR></eSearchResult>"),
                  FakeResponse(ESEARCH)]
        payload, calls, _ = call(script, pm.pubmed_search_articles, "graphene", summary_count=0)
        self.assertEqual(len(calls), 2)
        self.assertEqual(payload["pmids"], ["111", "222"])

    def test_cannot_retrieve_pmid_is_an_error_path(self):
        script = FakeResponse("<PubmedArticleSet><ErrorList>"
                              "<CannotRetrievePMID>111</CannotRetrievePMID></ErrorList>"
                              "</PubmedArticleSet>")
        payload, calls, _ = call([script], pm.pubmed_fetch_articles, ["111"])
        self.assertEqual(len(calls), 7)
        self.assertIn("NCBI API Error: 111", payload["error"])

    def test_html_body_is_treated_as_rate_limited(self):
        script = FakeResponse("<html><body>Too Many Requests</body></html>")
        payload, calls, _ = call([script], pm.pubmed_search_articles, "graphene")
        self.assertEqual(len(calls), 7)
        self.assertIn("likely rate-limited", payload["error"])
        self.assertTrue(payload["retryable"])

    def test_ncbi_cpp_trace_is_rewritten(self):
        script = FakeResponse("<eSearchResult><ERROR>NCBI C++ Exception: closed connection"
                              "</ERROR></eSearchResult>")
        payload, _, _ = call([script], pm.pubmed_search_articles, "graphene")
        self.assertIn("connection reset", payload["error"])
        self.assertNotIn("CException", payload["error"])

    def test_warnings_alone_never_fail(self):
        script = FakeResponse("<eSearchResult><Count>0</Count><IdList/><WarningList>"
                              "<OutputMessage>Quoted phrase not found</OutputMessage>"
                              "</WarningList></eSearchResult>")
        payload, calls, _ = call([script], pm.pubmed_search_articles, "graphene")
        self.assertEqual(len(calls), 1)
        self.assertEqual(payload["totalFound"], 0)
        self.assertEqual(payload["notice"], pm.NO_RESULT_NOTICE)

    def test_lowercase_pmc_error_element_is_data_not_a_failure(self):
        payload, calls, _ = call([FakeResponse(PMC_ARTICLESET)], pm.pubmed_fetch_fulltext,
                                 pmcids=["PMC9999999"])
        self.assertEqual(len(calls), 1)
        self.assertEqual(payload["totalReturned"], 1)
        self.assertIn("note", payload["articles"][0]["sections"][2]["text"])


class TransportOwnership(Base):
    """Quirk 3: spacing, the retry ladder and the budget belong to the transport."""

    def test_retry_policy_is_seven_attempts_inside_sixty_seconds(self):
        self.assertEqual(pm.RETRY.attempts, 7)
        self.assertEqual(pm.RETRY.deadline, 60.0)

    def test_429_runs_the_seven_attempt_ladder(self):
        payload, calls, _ = call([http_error(429, "slow down")], pm.pubmed_search_articles,
                                 "graphene")
        self.assertEqual(len(calls), 7)
        self.assertEqual(payload["status"], 429)
        self.assertTrue(payload["retryable"])

    def test_second_call_to_the_host_is_spaced_by_the_transport_gate(self):
        call([FakeResponse(ESEARCH)], pm.pubmed_search_articles, "graphene", summary_count=0)
        _, _, slept = call([FakeResponse(ESEARCH)], pm.pubmed_search_articles, "graphene",
                           summary_count=0)
        waits = [args[0] for args, _ in slept.call_args_list]
        self.assertEqual(len(waits), 1)
        self.assertTrue(0 < waits[0] <= 0.34)

    def test_adapter_declares_no_http_policy_of_its_own(self):
        self.assertFalse(hasattr(pm, "time"))
        self.assertNotIn("min_interval", pm._eutils.__code__.co_varnames)

    def test_api_key_never_survives_in_an_error(self):
        with mock.patch.dict("os.environ", {"NCBI_API_KEY": "test-ncbi-key"}):
            payload, _, _ = call([http_error(403, '{"error":"key test-ncbi-key rejected"}')],
                                 pm.pubmed_search_articles, "graphene")
        self.assertNotIn("test-ncbi-key", json.dumps(payload))
        self.assertEqual(payload["status"], 403)
        self.assertFalse(payload["retryable"])


class SearchArticles(Base):
    def test_filters_are_appended_in_order_and_reported(self):
        payload, calls, _ = call([FakeResponse(ESEARCH)], pm.pubmed_search_articles, "graphene",
                                 min_date="2020-01-01", max_date="2024", author="Ada One",
                                 journal="Nature", mesh_terms=["Graphite", "Graphene"],
                                 language="eng", has_abstract=True, free_full_text=True,
                                 species="humans", publication_types=["Review"],
                                 summary_count=0)
        self.assertEqual(payload["query"], "graphene")
        self.assertEqual(
            payload["effectiveQuery"],
            'graphene AND (2020/01/01[pdat] : 2024[pdat]) AND ("Review"[Publication Type]) '
            'AND "Ada One"[Author] AND "Nature"[Journal] '
            'AND ("Graphite"[MeSH Terms] AND "Graphene"[MeSH Terms]) AND "eng"[Language] '
            'AND hasabstract[text word] AND free full text[filter] AND humans[MeSH Terms]')
        self.assertEqual(payload["appliedFilters"]["dateRange"],
                         {"minDate": "2020/01/01", "maxDate": "2024", "dateType": "pdat"})
        self.assertEqual(payload["appliedFilters"]["meshTerms"], ["Graphite", "Graphene"])
        self.assertEqual(payload["totalFound"], 120)
        self.assertEqual(payload["pmids"], ["111", "222"])
        self.assertEqual(payload["summaries"], [])
        self.assertEqual(len(calls), 1)
        self.assertNotIn("usehistory", query_of(calls))

    def test_summary_count_defaults_to_five(self):
        payload, calls, _ = call([FakeResponse(ESEARCH), FakeResponse(ESUMMARY_V2)],
                                 pm.pubmed_search_articles, "graphene")
        self.assertEqual(len(calls), 2)
        self.assertEqual(query_of(calls, 0)["usehistory"], ["y"])
        self.assertEqual(query_of(calls, 1)["retmax"], ["2"])
        self.assertEqual(len(payload["summaries"]), 1)
        self.assertEqual(payload["summaries"][0]["authors"],
                         "Ada One, Bo Two, Cy Three, et al.")

    def test_a_half_open_date_range_is_not_applied(self):
        payload, _, _ = call([FakeResponse(ESEARCH)], pm.pubmed_search_articles, "graphene",
                              min_date="2020")
        self.assertEqual(payload["effectiveQuery"], "graphene")
        self.assertEqual(payload["appliedFilters"], {})

    def test_search_url_is_encode_uri_component_encoded(self):
        payload, _, _ = call([FakeResponse(ESEARCH)], pm.pubmed_search_articles, "a b&c")
        self.assertEqual(payload["searchUrl"], "https://pubmed.ncbi.nlm.nih.gov/?term=a%20b%26c")

    def test_summaries_come_from_esummary_v2_over_the_history_server(self):
        payload, calls, _ = call([FakeResponse(ESEARCH), FakeResponse(ESUMMARY_V2)],
                                 pm.pubmed_search_articles, "graphene", summary_count=5)
        self.assertEqual(len(calls), 2)
        self.assertEqual(query_of(calls, 1)["WebEnv"], ["NCID_1"])
        self.assertEqual(query_of(calls, 1)["query_key"], ["1"])
        self.assertEqual(query_of(calls, 1)["retmax"], ["2"])
        self.assertNotIn("id", query_of(calls, 1))
        summary = payload["summaries"][0]
        self.assertEqual(summary["authors"], "Ada One, Bo Two, Cy Three, et al.")
        self.assertEqual(summary["pubDate"], "2013-01-15")
        self.assertEqual(summary["pmcId"], "PMC9999999")
        self.assertEqual(summary["pmcUrl"], "https://www.ncbi.nlm.nih.gov/pmc/articles/PMC9999999/")
        self.assertEqual(summary["pubmedUrl"], "https://pubmed.ncbi.nlm.nih.gov/111/")
        self.assertNotIn("epubDate", summary)

    def test_v2_ids_carry_the_doi_from_child_elements(self):
        payload, _, _ = call([FakeResponse(ESEARCH), FakeResponse(ESUMMARY_V2)],
                             pm.pubmed_search_articles, "graphene", summary_count=5)
        self.assertEqual(payload["summaries"][0]["doi"], "10.1038/nature12373")

    def test_legacy_attribute_ids_are_still_read(self):
        legacy = ESUMMARY_V2.replace(
            "<ArticleId><IdType>doi</IdType><IdTypeN>3</IdTypeN>\n"
            "<Value>10.1038/nature12373</Value></ArticleId>",
            '<ArticleId IdType="doi">10.1038/nature12373</ArticleId>')
        payload, _, _ = call([FakeResponse(ESEARCH), FakeResponse(legacy)],
                             pm.pubmed_search_articles, "graphene", summary_count=5)
        self.assertEqual(payload["summaries"][0]["doi"], "10.1038/nature12373")

    def test_summaries_fall_back_to_ids_without_a_history_server(self):
        bare = ESEARCH.replace("<WebEnv>NCID_1</WebEnv>", "").replace("<QueryKey>1</QueryKey>", "")
        _, calls, _ = call([FakeResponse(bare), FakeResponse(ESUMMARY_V2)],
                           pm.pubmed_search_articles, "graphene", summary_count=1)
        self.assertEqual(query_of(calls, 1)["id"], ["111"])

    def test_empty_result_notices_distinguish_filters(self):
        empty = "<eSearchResult><Count>0</Count><IdList/></eSearchResult>"
        payload, _, _ = call([FakeResponse(empty)], pm.pubmed_search_articles, "graphene")
        self.assertEqual(payload["notice"], pm.NO_RESULT_NOTICE)
        payload, _, _ = call([FakeResponse(empty)], pm.pubmed_search_articles, "graphene",
                              author="Nobody")
        self.assertEqual(payload["notice"], pm.FILTERED_NOTICE)

    def test_offset_overshoot_is_reported(self):
        overshoot = "<eSearchResult><Count>120</Count><IdList/></eSearchResult>"
        payload, _, _ = call([FakeResponse(overshoot)], pm.pubmed_search_articles, "graphene",
                              offset=200)
        self.assertIn("Offset 200 exceeds totalFound (120)", payload["notice"])

    def test_invalid_date_is_rejected_without_a_request(self):
        payload, calls, _ = call([FakeResponse(ESEARCH)], pm.pubmed_search_articles, "graphene",
                                 min_date="last year", max_date="2024")
        self.assertEqual(calls, [])
        self.assertIn("Invalid date", payload["error"])

    def test_empty_query_is_rejected_without_a_request(self):
        payload, calls, _ = call([FakeResponse(ESEARCH)], pm.pubmed_search_articles, "   ",
                                 publication_types=["Review"])
        self.assertEqual(calls, [])
        self.assertIn("query must not be empty", payload["error"])

    def test_empty_filter_items_are_rejected_without_a_request(self):
        payload, calls, _ = call([FakeResponse(ESEARCH)], pm.pubmed_search_articles, "graphene",
                                 publication_types=[""])
        self.assertEqual(calls, [])
        self.assertIn("publication_types must not contain empty values", payload["error"])
        payload, calls, _ = call([FakeResponse(ESEARCH)], pm.pubmed_search_articles, "graphene",
                                 mesh_terms=[""])
        self.assertEqual(calls, [])
        self.assertIn("mesh_terms must not contain empty values", payload["error"])

    def test_blank_scalar_filters_are_rejected_without_a_request(self):
        for kwargs, name in (({"author": '" '}, "author"), ({"author": "   "}, "author"),
                             ({"journal": '""'}, "journal"), ({"language": "  "}, "language")):
            with self.subTest(kwargs=kwargs):
                payload, calls, _ = call([FakeResponse(ESEARCH)], pm.pubmed_search_articles,
                                         "graphene", **kwargs)
                self.assertEqual(calls, [])
                self.assertIn(f"{name} must not contain empty values", payload["error"])

    def test_filter_lists_over_fifty_items_are_rejected_without_a_request(self):
        payload, calls, _ = call([FakeResponse(ESEARCH)], pm.pubmed_search_articles, "graphene",
                                 publication_types=["Review"] * 51)
        self.assertEqual(calls, [])
        self.assertIn("publication_types must be between 1 and 50", payload["error"])
        payload, calls, _ = call([FakeResponse(ESEARCH)], pm.pubmed_search_articles, "graphene",
                                 mesh_terms=["Graphene"] * 51)
        self.assertEqual(calls, [])
        self.assertIn("mesh_terms must be between 1 and 50", payload["error"])

    def test_journal_sort_is_mapped_to_the_ncbi_name(self):
        _, calls, _ = call([FakeResponse(ESEARCH)], pm.pubmed_search_articles, "graphene",
                           sort="journal")
        self.assertEqual(query_of(calls)["sort"], ["JournalName"])
        self.assertIn("journal", pm.SORTS)

    def test_unexpected_search_root_is_an_error(self):
        payload, _, _ = call([FakeResponse("<SomethingElse/>")], pm.pubmed_search_articles,
                             "graphene")
        self.assertIn("Invalid ESearch response from NCBI: missing eSearchResult",
                      payload["error"])

    def test_empty_page_with_nonzero_total_carries_a_notice(self):
        empty = "<eSearchResult><Count>120</Count><IdList/></eSearchResult>"
        payload, _, _ = call([FakeResponse(empty)], pm.pubmed_search_articles, "graphene")
        self.assertEqual(payload["totalFound"], 120)
        self.assertEqual(payload["pmids"], [])
        self.assertIn("totalFound is 120", payload["notice"])


class FetchArticles(Base):
    def test_article_projection(self):
        payload, _, _ = call([FakeResponse(ARTICLE)], pm.pubmed_fetch_articles, ["111"],
                             include_grants=True)
        article = payload["articles"][0]
        self.assertEqual(article["pmid"], "111")
        self.assertEqual(article["title"], "Graphene ² films")
        self.assertEqual(article["abstractText"],
                         "BACKGROUND: Background text.\n\nRESULTS: Result text.")
        self.assertEqual(article["affiliations"], ["Uni A"])
        self.assertEqual(article["authors"], [
            {"lastName": "One", "firstName": "Ada", "initials": "A", "affiliationIndices": [0],
             "orcid": "https://orcid.org/0000-0001"},
            {"collectiveName": "The Consortium"}])
        self.assertEqual(article["journalInfo"], {
            "title": "Nature", "isoAbbreviation": "Nature", "volume": "12", "issue": "3",
            "pages": "737-8",
            "publicationDate": {"year": "2013", "month": "Jan", "day": "15"},
            "eIssn": "1234-5678"})
        self.assertEqual(article["publicationTypes"], ["Journal Article"])
        self.assertEqual(article["keywords"], ["graphene"])
        self.assertEqual(article["meshTerms"], [{
            "descriptorName": "Graphite", "isMajorTopic": True, "descriptorUi": "D01",
            "qualifiers": [{"qualifierName": "chemistry", "isMajorTopic": False,
                            "qualifierUi": "Q1"}]}])
        self.assertEqual(article["grantList"], [{"grantId": "R01", "agency": "NIH"}])
        self.assertEqual(article["doi"], "10.1038/nature12373")
        self.assertEqual(article["pmcId"], "PMC9999999")
        self.assertEqual(article["pubmedUrl"], "https://pubmed.ncbi.nlm.nih.gov/111/")
        self.assertEqual(article["pmcUrl"],
                         "https://www.ncbi.nlm.nih.gov/pmc/articles/PMC9999999/")
        self.assertEqual(payload["totalReturned"], 1)
        self.assertNotIn("unavailablePmids", payload)

    def test_mesh_and_grants_are_optional(self):
        payload, _, _ = call([FakeResponse(ARTICLE)], pm.pubmed_fetch_articles, ["111"],
                             include_mesh=False)
        self.assertNotIn("meshTerms", payload["articles"][0])
        self.assertNotIn("grantList", payload["articles"][0])

    def test_unresolved_pmids_are_reported(self):
        payload, _, _ = call([FakeResponse(ARTICLE)], pm.pubmed_fetch_articles, ["111", "222"])
        self.assertEqual(payload["unavailablePmids"], ["222"])

    def test_a_missing_wrapper_is_a_domain_error(self):
        payload, _, _ = call([FakeResponse("<SomethingElse/>")], pm.pubmed_fetch_articles, ["111"])
        self.assertEqual(payload, {"error": "Invalid EFetch response from NCBI: missing "
                                            "PubmedArticleSet"})

    def test_non_numeric_pmid_is_rejected_without_a_request(self):
        payload, calls, _ = call([FakeResponse(ARTICLE)], pm.pubmed_fetch_articles, ["10.1038/x"])
        self.assertEqual(calls, [])
        self.assertIn("Invalid PMID", payload["error"])

    def test_record_without_article_does_not_abort_the_batch(self):
        xml = ("<PubmedArticleSet><PubmedArticle><MedlineCitation><PMID>222</PMID>"
               "</MedlineCitation></PubmedArticle></PubmedArticleSet>")
        payload, _, _ = call([FakeResponse(xml)], pm.pubmed_fetch_articles, ["222"])
        self.assertEqual(payload["totalReturned"], 1)
        self.assertEqual(payload["articles"][0]["pmid"], "222")


class FormatCitations(Base):
    def test_apa_bibtex_and_ris(self):
        payload, _, _ = call([FakeResponse(ARTICLE)], pm.pubmed_format_citations, ["111"],
                             format=["apa", "bibtex", "ris"])
        citations = payload["citations"][0]["citations"]
        self.assertEqual(citations["apa"],
                         "One, A., & The Consortium. (2013). Graphene ² films. *Nature*, *12*(3), "
                         "737-8. https://doi.org/10.1038/nature12373")
        bibtex = citations["bibtex"]
        self.assertTrue(bibtex.startswith("@article{pmid111,\n"))
        self.assertIn("  author   = {{One}, Ada and {The Consortium}}", bibtex)
        self.assertIn("  title    = {{Graphene ² films}}", bibtex)
        self.assertIn("  keywords = {graphene, Graphite}", bibtex)
        self.assertTrue(bibtex.endswith("\n}"))
        ris = citations["ris"]
        self.assertIn("TY  - JOUR", ris)
        self.assertIn("SP  - 737", ris)
        self.assertIn("EP  - 738", ris)
        self.assertIn("UR  - https://pmc.ncbi.nlm.nih.gov/articles/PMC9999999/", ris)
        self.assertTrue(ris.endswith("ER  - "))
        self.assertEqual(payload["totalSubmitted"], 1)
        self.assertEqual(payload["totalFormatted"], 1)

    def test_unknown_style_is_rejected_without_a_request(self):
        payload, calls, _ = call([FakeResponse(ARTICLE)], pm.pubmed_format_citations, ["111"],
                                 format="chicago")
        self.assertEqual(calls, [])
        self.assertIn("format must be one of", payload["error"])

    def test_unexpected_root_is_an_error(self):
        payload, _, _ = call([FakeResponse("<SomethingElse/>")], pm.pubmed_format_citations,
                             ["111"])
        self.assertEqual(payload, {"error": "Invalid EFetch response from NCBI: missing "
                                            "PubmedArticleSet"})

    def test_apa_derives_initials_when_initialstag_is_absent(self):
        xml = ARTICLE.replace(
            "<LastName>One</LastName><ForeName>Ada</ForeName><Initials>A</Initials>",
            "<LastName>Doe</LastName><ForeName>Jane</ForeName>")
        payload, _, _ = call([FakeResponse(xml)], pm.pubmed_format_citations, ["111"])
        apa = payload["citations"][0]["citations"]["apa"]
        self.assertTrue(apa.startswith("Doe, J., & The Consortium."))


class FindRelated(Base):
    def test_similar_sorts_by_score_and_counts_before_truncation(self):
        payload, calls, _ = call([FakeResponse(ELINK), FakeResponse(OLD_DOCSUM)],
                                 pm.pubmed_find_related, "111", max_results=1)
        self.assertEqual(path_of(calls), "/entrez/eutils/elink.fcgi")
        self.assertEqual(query_of(calls)["cmd"], ["neighbor_score"])
        self.assertEqual(payload["totalFound"], 2)
        self.assertEqual([article["pmid"] for article in payload["articles"]], ["333"])
        self.assertEqual(payload["articles"][0]["score"], 20.0)
        self.assertEqual(query_of(calls, 1)["id"], ["333"])

    def test_cited_by_uses_the_citedin_linkname(self):
        _, calls, _ = call([FakeResponse(ELINK), FakeResponse(OLD_DOCSUM)],
                           pm.pubmed_find_related, "111", relationship="cited_by")
        self.assertEqual(query_of(calls)["linkname"], ["pubmed_pubmed_citedin"])

    def test_empty_references_get_a_pmc_aware_notice(self):
        empty = "<eLinkResult><LinkSet><IdList><Id>111</Id></IdList></LinkSet></eLinkResult>"
        payload, calls, _ = call([FakeResponse(empty), FakeResponse(OLD_DOCSUM)],
                                 pm.pubmed_find_related, "111", relationship="references")
        self.assertEqual(len(calls), 2)
        self.assertEqual(payload["articles"], [])
        self.assertEqual(payload["notice"],
                         "No reference list found in PMC for PMID 111 (PMCID PMC9999999).")

    def test_empty_references_without_a_pmc_id_explain_the_limit(self):
        bare = OLD_DOCSUM.replace('<Item Name="pmc" Type="String">PMC9999999</Item>', "")
        empty = "<eLinkResult><LinkSet><IdList><Id>111</Id></IdList></LinkSet></eLinkResult>"
        payload, _, _ = call([FakeResponse(empty), FakeResponse(bare)],
                             pm.pubmed_find_related, "111", relationship="references")
        self.assertIn("has no PMCID", payload["notice"])

    def test_unexpected_root_is_an_error(self):
        payload, _, _ = call([FakeResponse("<SomethingElse/>")], pm.pubmed_find_related, "111")
        self.assertEqual(payload, {"error": "Invalid ELink response from NCBI: missing eLinkResult"})


class LookupMesh(Base):
    def test_exact_heading_ranks_first_with_details(self):
        broad = "<eSearchResult><Count>2</Count><IdList><Id>68000002</Id><Id>68000001</Id>" \
                "</IdList></eSearchResult>"
        exact = "<eSearchResult><Count>1</Count><IdList><Id>68000001</Id></IdList></eSearchResult>"
        payload, calls, _ = call([FakeResponse(broad), FakeResponse(exact),
                                  FakeResponse(MESH_DOCSUM)],
                                 pm.pubmed_lookup_mesh, "graphite")
        self.assertEqual(len(calls), 3)
        self.assertEqual(query_of(calls, 1)["term"], ["graphite[MH]"])
        self.assertEqual(query_of(calls, 2)["db"], ["mesh"])
        first = payload["results"][0]
        self.assertEqual(first["meshId"], "68000001")
        self.assertEqual(first["name"], "Graphite")
        self.assertEqual(first["scopeNote"], "A scope note.")
        self.assertEqual(first["entryTerms"], ["Graphite", "Graphene"])
        self.assertEqual(first["treeNumbers"], ["D01.268.150"])

    def test_details_are_dropped_on_request(self):
        broad = "<eSearchResult><Count>1</Count><IdList><Id>68000001</Id></IdList></eSearchResult>"
        payload, _, _ = call([FakeResponse(broad), FakeResponse(broad), FakeResponse(MESH_DOCSUM)],
                             pm.pubmed_lookup_mesh, "graphite", include_details=False)
        self.assertEqual(payload["results"][0], {"meshId": "68000001", "name": "Graphite"})

    def test_no_match_carries_the_recovery_notice(self):
        empty = "<eSearchResult><Count>0</Count><IdList/></eSearchResult>"
        payload, _, _ = call([FakeResponse(empty), FakeResponse(empty)],
                             pm.pubmed_lookup_mesh, "graphen")
        self.assertEqual(payload["results"], [])
        self.assertIn("pubmed_spell_check", payload["notice"])

    def test_missing_docsums_do_not_fabricate_names(self):
        esearch = ("<eSearchResult><Count>2</Count><IdList><Id>D1</Id><Id>D2</Id>"
                   "</IdList></eSearchResult>")
        payload, _, _ = call([FakeResponse(esearch), FakeResponse("<eSummaryResult/>")],
                             pm.pubmed_lookup_mesh, "graphite[MH]")
        self.assertEqual(payload["results"], [])
        self.assertIn("no MeSH summaries", payload["notice"])

    def test_doc_without_mesh_terms_list_still_projects_details(self):
        broad = "<eSearchResult><Count>1</Count><IdList><Id>68000001</Id></IdList></eSearchResult>"
        docsum = ("<eSummaryResult><DocSum><Id>68000001</Id>"
                  '<Item Name="DS_ScopeNote" Type="String">Only note.</Item>'
                  "</DocSum></eSummaryResult>")
        payload, _, _ = call([FakeResponse(broad), FakeResponse(broad), FakeResponse(docsum)],
                             pm.pubmed_lookup_mesh, "graphite", include_details=True)
        self.assertEqual(payload["results"], [{"meshId": "68000001", "name": "68000001",
                                               "scopeNote": "Only note."}])


class LookupCitation(Base):
    def test_bdata_joins_on_bare_carriage_returns_and_is_parsed_as_text(self):
        text = ("Nature|2013|12|737|One A|1|222\r\n"
                "Nature|1999|||Other X|2|222\r\n"
                "Nature||||One A|3|NOT_FOUND")
        docsum = OLD_DOCSUM.replace("<Id>111</Id>", "<Id>222</Id>")
        payload, calls, _ = call([FakeResponse(text), FakeResponse(docsum)],
                                 pm.pubmed_lookup_citation,
                                 [pm.Citation(journal="Nature", year="2013", volume="12",
                                              first_page="737", author_name="One A"),
                                  pm.Citation(journal="Nature", year="1999", author_name="Other X"),
                                  pm.Citation(journal="Nature", author_name="One A")])
        self.assertEqual(path_of(calls), "/entrez/eutils/ecitmatch.cgi")
        bdata = query_of(calls)["bdata"][0]
        self.assertIn("\r", bdata)
        self.assertNotIn("\n", bdata)
        self.assertEqual(bdata.count("\r"), 2)
        self.assertEqual(query_of(calls)["db"], ["pubmed"])
        self.assertEqual(query_of(calls, 1)["id"], ["222"])
        results = payload["results"]
        self.assertEqual([entry["status"] for entry in results],
                         ["matched", "matched", "not_found"])
        self.assertEqual(results[0]["pmid"], "222")
        self.assertEqual(results[0]["matchedFirstAuthor"], "One A")
        self.assertNotIn("warnings", results[0])
        self.assertEqual([warning["code"] for warning in results[1]["warnings"]],
                         ["author_mismatch", "year_mismatch"])
        self.assertEqual(results[2]["detail"], "NOT_FOUND")
        self.assertNotIn("pmid", results[2])
        self.assertEqual(payload["totalMatched"], 2)
        self.assertEqual(payload["totalSubmitted"], 3)
        self.assertEqual(payload["totalWarnings"], 1)

    def test_ambiguous_matches_carry_their_candidates(self):
        text = "Nature|2013|12|737|One A|1|AMBIGUOUS 333 444"
        payload, calls, _ = call([FakeResponse(text)], pm.pubmed_lookup_citation,
                                 [pm.Citation(journal="Nature", author_name="One A")])
        self.assertEqual(len(calls), 1)
        self.assertEqual(payload["results"][0], {"key": "1", "matched": False,
                                                 "status": "ambiguous",
                                                 "detail": "AMBIGUOUS 333 444",
                                                 "candidatePmids": ["333", "444"]})

    def test_a_citation_without_bibliographic_fields_is_rejected(self):
        payload, calls, _ = call([FakeResponse("")], pm.pubmed_lookup_citation,
                                 [pm.Citation(key="1")])
        self.assertEqual(calls, [])
        self.assertIn("at least one bibliographic field", payload["error"])

    def test_empty_key_is_rejected_without_a_request(self):
        payload, calls, _ = call([FakeResponse("")], pm.pubmed_lookup_citation,
                                 [pm.Citation(journal="Nature", key="")])
        self.assertEqual(calls, [])
        self.assertIn("key must not be empty", payload["error"])

    def test_duplicate_key_is_rejected_without_a_request(self):
        payload, calls, _ = call([FakeResponse("")], pm.pubmed_lookup_citation,
                                 [pm.Citation(journal="Nature", key="2"),
                                  pm.Citation(journal="Nature")])
        self.assertEqual(calls, [])
        self.assertIn("Duplicate citation key", payload["error"])


class ConvertIds(Base):
    def test_records_and_the_pmc_rewrite(self):
        payload, calls, _ = call([FakeResponse(IDCONV)], pm.pubmed_convert_ids, ["111", "222"],
                                 "pmid")
        self.assertTrue(calls[0]["url"].startswith(pm.IDCONV_URL))
        self.assertEqual(query_of(calls)["idtype"], ["pmid"])
        self.assertEqual(payload["records"][0], {"requestedId": "111", "pmid": "111",
                                                 "pmcid": "PMC9999999",
                                                 "doi": "10.1038/nature12373"})
        self.assertEqual(payload["records"][1]["errmsg"], pm.PMC_NOT_FOUND_REWRITE)
        self.assertEqual(payload["totalConverted"], 1)
        self.assertEqual(payload["totalSubmitted"], 2)

    def test_unknown_id_type_is_rejected_without_a_request(self):
        payload, calls, _ = call([FakeResponse(IDCONV)], pm.pubmed_convert_ids, ["111"], "orcid")
        self.assertEqual(calls, [])
        self.assertIn("id_type must be one of", payload["error"])

    def test_error_status_is_not_projected_as_empty_records(self):
        error = {"status": "error", "message": "Invalid id type supplied"}
        payload, _, _ = call([FakeResponse(error)], pm.pubmed_convert_ids, ["111"], "pmid")
        self.assertIn("Invalid id type supplied", payload["error"])
        payload, _, _ = call([FakeResponse({"status": "ok"})], pm.pubmed_convert_ids,
                             ["111"], "pmid")
        self.assertIn("missing records", payload["error"])


class SpellCheck(Base):
    def test_suggestion(self):
        script = FakeResponse("<eSpellResult><Query>graphen</Query>"
                              "<CorrectedQuery>graphene</CorrectedQuery></eSpellResult>")
        payload, calls, _ = call([script], pm.pubmed_spell_check, "graphen")
        self.assertEqual(path_of(calls), "/entrez/eutils/espell.fcgi")
        self.assertEqual(payload, {"original": "graphen", "corrected": "graphene",
                                   "hasSuggestion": True})

    def test_no_suggestion_keeps_the_original(self):
        script = FakeResponse("<eSpellResult><Query>graphene</Query></eSpellResult>")
        payload, _, _ = call([script], pm.pubmed_spell_check, "graphene")
        self.assertEqual(payload, {"original": "graphene", "corrected": "graphene",
                                   "hasSuggestion": False})

    def test_unexpected_root_is_an_error(self):
        payload, _, _ = call([FakeResponse("<SomethingElse/>")], pm.pubmed_spell_check,
                             "graphene")
        self.assertEqual(payload, {"error": "Invalid ESpell response from NCBI: "
                                            "missing eSpellResult"})


class FetchFulltext(Base):
    def test_pmc_projection_sections_and_missing_ids(self):
        payload, _, _ = call([FakeResponse(PMC_ARTICLESET)], pm.pubmed_fetch_fulltext,
                             pmcids=["PMC9999999", "PMC8888888"], include_references=True)
        article = payload["articles"][0]
        self.assertEqual(article["source"], "pmc")
        self.assertEqual(article["pmcId"], "PMC9999999")
        self.assertEqual(article["pmid"], "111")
        self.assertEqual(article["authors"], [{"lastName": "One", "givenNames": "Ada"},
                                              {"collectiveName": "The Consortium"}])
        self.assertEqual(article["journal"], {"title": "Nature", "issn": "1234-5678",
                                              "volume": "12", "issue": "3", "pages": "737-748"})
        self.assertEqual(article["publicationDate"], {"year": "2013", "month": "1", "day": "10"})
        self.assertEqual(article["abstract"], "Background: Intro text.")
        self.assertEqual(article["sections"], [
            {"title": "Introduction", "label": "1", "text": "First para.\n\nSecond para.",
             "subsections": [{"title": "Sub", "text": "Sub para."}]},
            {"text": "Loose para."},
            {"title": "Errors", "text": "Reported note inline."}])
        self.assertEqual(article["references"], [{"id": "r1", "label": "1",
                                                  "citation": "One A. Nature. 2013."}])
        self.assertEqual(article["pmcUrl"],
                         "https://www.ncbi.nlm.nih.gov/pmc/articles/PMC9999999/")
        self.assertEqual(article["pubmedUrl"], "https://pubmed.ncbi.nlm.nih.gov/111/")
        self.assertEqual(payload["unavailablePmcIds"], ["PMC8888888"])

    def test_sections_filter_and_truncation(self):
        payload, _, _ = call([FakeResponse(PMC_ARTICLESET)], pm.pubmed_fetch_fulltext,
                             pmcids=["PMC9999999"], sections=["intro"], max_sections=1)
        article = payload["articles"][0]
        self.assertEqual(article["sections"], [
            {"title": "Introduction", "label": "1", "text": "First para.\n\nSecond para.",
             "subsections": [{"title": "Sub", "text": "Sub para."}]}])
        self.assertNotIn("references", article)

    def test_compact_authors_formats_brief_string(self):
        contrib = "".join(
            f'<contrib contrib-type="author"><name><surname>Last{i}</surname>'
            f'<given-names>Given{i}</given-names></name></contrib>'
            for i in range(1, 31)) + '<contrib><collab>The Consortium</collab></contrib>'
        xml = PMC_ARTICLESET.replace(
            PMC_ARTICLESET[PMC_ARTICLESET.index("<contrib-group>"):
                           PMC_ARTICLESET.index("</contrib-group>") + len("</contrib-group>")],
            f"<contrib-group>{contrib}</contrib-group>")
        full, _, _ = call([FakeResponse(xml)], pm.pubmed_fetch_fulltext, pmcids=["PMC9999999"])
        compact, _, _ = call([FakeResponse(xml)], pm.pubmed_fetch_fulltext, pmcids=["PMC9999999"],
                             compact_authors=True)
        self.assertEqual(len(full["articles"][0]["authors"]), 31)
        self.assertEqual(compact["articles"][0]["authors"],
                         "Given1 Last1, Given2 Last2, Given3 Last3, et al.")
        self.assertLess(len(json.dumps(compact["articles"][0]["authors"])),
                        len(json.dumps(full["articles"][0]["authors"])) / 5)
        self.assertEqual(compact["articles"][0]["sections"], full["articles"][0]["sections"])

    def test_compact_authors_handles_collective_and_absent_authors(self):
        payload, _, _ = call([FakeResponse(PMC_ARTICLESET)], pm.pubmed_fetch_fulltext,
                             pmcids=["PMC9999999"], compact_authors=True)
        self.assertEqual(payload["articles"][0]["authors"], "Ada One, The Consortium")
        bare = "<pmc-articleset><article><body><p>Body text.</p></body></article></pmc-articleset>"
        payload, _, _ = call([FakeResponse(bare)], pm.pubmed_fetch_fulltext,
                             pmcids=["PMC123"], compact_authors=True)
        self.assertNotIn("authors", payload["articles"][0])

    def test_the_filter_only_sees_top_level_sections(self):
        payload, _, _ = call([FakeResponse(PMC_ARTICLESET)], pm.pubmed_fetch_fulltext,
                             pmcids=["PMC9999999"], sections=["sub"])
        self.assertEqual(payload["articles"][0]["sections"], [])

    def test_pmid_path_converts_then_reports_the_open_access_copy(self):
        idconv = {"records": [{"requested-id": "111", "pmid": "111"}]}
        payload, calls, _ = call([FakeResponse(idconv), FakeResponse(ARTICLE),
                                  FakeResponse(UNPAYWALL)],
                                 pm.pubmed_fetch_fulltext, pmids=["111"])
        self.assertEqual(len(calls), 3)
        self.assertEqual(query_of(calls, 1)["db"], ["pubmed"])
        self.assertEqual(calls[2]["url"],
                         "https://api.unpaywall.org/v2/10.1038%2Fnature12373?email="
                         "test-contact%40example.com")
        self.assertEqual(payload["articles"], [])
        self.assertEqual(payload["unavailable"], [{
            "pmid": "111", "reason": "extraction-unsupported",
            "detail": "Open-access copy found, but this build has no HTML/PDF text extractor; "
                      "fetch sourceUrl directly.",
            "sourceUrl": "https://example.org/a.pdf"}])

    def test_unknown_doi_is_reported_as_no_oa(self):
        idconv = {"records": [{"requested-id": "111", "pmid": "111", "doi": "10.1/x"}]}
        not_oa = {"is_oa": False}
        payload, _, _ = call([FakeResponse(idconv), FakeResponse(not_oa)],
                             pm.pubmed_fetch_fulltext, pmids=["111"])
        self.assertEqual(payload["unavailable"],
                         [{"pmid": "111", "reason": "no-oa", "detail": "No open-access copy indexed"}])

    def test_both_or_neither_id_list_is_rejected(self):
        payload, calls, _ = call([FakeResponse(PMC_ARTICLESET)], pm.pubmed_fetch_fulltext,
                                 pmcids=["PMC9999999"], pmids=["111"])
        self.assertEqual(calls, [])
        self.assertEqual(payload, {"error": "Provide exactly one of pmcids or pmids."})

    def test_malformed_pmcid_is_rejected_without_a_request(self):
        payload, calls, _ = call([FakeResponse(PMC_ARTICLESET)], pm.pubmed_fetch_fulltext,
                                 pmcids=["PM123"])
        self.assertEqual(calls, [])
        self.assertIn("Invalid PMC ID", payload["error"])

    def test_pmc_article_without_front_does_not_abort(self):
        xml = "<pmc-articleset><article><body><p>Body text.</p></body></article></pmc-articleset>"
        payload, _, _ = call([FakeResponse(xml)], pm.pubmed_fetch_fulltext, pmcids=["PMC123"])
        self.assertEqual(payload["totalReturned"], 1)
        self.assertEqual(payload["articles"][0]["sections"], [{"text": "Body text."}])
        self.assertNotIn("pmcId", payload["articles"][0])
        self.assertNotIn("pmcUrl", payload["articles"][0])
        self.assertEqual(payload["unavailablePmcIds"], ["PMC123"])

    def test_backfill_with_unexpected_root_is_an_error(self):
        idconv = {"status": "ok", "records": [{"requested-id": "111", "pmid": "111"}]}
        payload, _, _ = call([FakeResponse(idconv), FakeResponse("<SomethingElse/>")],
                             pm.pubmed_fetch_fulltext, pmids=["111"])
        self.assertEqual(payload, {"error": "Invalid EFetch response from NCBI: missing "
                                            "PubmedArticleSet"})

    def test_fulltext_sections_are_capped_by_the_character_budget(self):
        big = "x" * 200
        xml = ("<pmc-articleset><article><front><article-meta>"
               "<article-id pub-id-type='pmcid'>9999999</article-id></article-meta></front>"
               f"<body><sec><title>Intro</title><p>{big}</p></sec>"
               f"<sec><title>Later</title><p>{big}</p></sec></body></article></pmc-articleset>")
        with mock.patch.object(pm, "FULLTEXT_CHAR_BUDGET", 50):
            payload, _, _ = call([FakeResponse(xml)], pm.pubmed_fetch_fulltext,
                                 pmcids=["PMC9999999"])
        sections = payload["articles"][0]["sections"]
        self.assertEqual(len(sections), 1)
        self.assertEqual(sections[0]["title"], "Intro")
        self.assertEqual(len(sections[0]["text"]), 50)
        self.assertIn("response budget", payload["notice"])


if __name__ == "__main__":
    unittest.main()
