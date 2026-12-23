"""Payload and fidelity contract for the 7 Crossref tools.

Spec §7.2 quirks 4/5/6/7 are each landed as their own class: the select= projection and its forced
DOI, cursor semantics and rejection mapping, ISSN pre-validation with DOI-resolver unwrapping, and
the JATS/MathML/entity text pipeline with its date chain.
Run: python -m unittest tests.test_crossref_payloads -v   (vendored CPython 3.12)
"""
import json
import unittest
import urllib.parse

from tests import http_fakes  # noqa: F401  (sets deterministic env before backend import)
from tests.http_fakes import FakeResponse, call_json, http_error, network_error

import crossref_mcp_server as cx


def ok(message):
    return FakeResponse({"status": "ok", "message": message})


def query_of(calls, index=0):
    return urllib.parse.parse_qs(urllib.parse.urlparse(calls[index]["url"]).query,
                                 keep_blank_values=True)


def path_of(calls, index=0):
    return urllib.parse.urlparse(calls[index]["url"]).path


WORK = {
    "DOI": "10.1038/nature12373",
    "title": ["A <i>Test</i> Work"],
    "type": "journal-article",
    "author": [
        {"given": "Ada", "family": "Lovelace", "ORCID": "0000-0001",
         "affiliation": [{"name": "Analytical  Engine  Co", "id": [{"id-type": "ROR", "id": "ror:1"}]}]},
        {"given": "Alan", "family": "Turing", "sequence": "additional"},
        {"name": "The Consortium", "sequence": "additional"},
    ],
    "editor": [{"given": "Grace", "family": "Hopper"}],
    "abstract": "<jats:p>See <jats:italic>Fig. 1</jats:italic> &amp; Table 2.</jats:p>",
    "is-referenced-by-count": 42,
    "references-count": 3,
    "container-title": ["Nature", "Nature (London)"],
    "volume": "501",
    "issue": "7468",
    "page": "295-301",
    "article-number": "A7",
    "ISSN": ["0028-0836", "1476-4687"],
    "publisher": "Springer Science and Business Media LLC",
    "member": "297",
    "published": {"date-parts": [[2013, 9, 19]]},
    "funder": [{"name": "NSF", "DOI": "10.13039/100000001",
                "id": [{"id-type": "ROR", "id": "ror:2"}], "award": ["1234"]}],
    "license": [{"URL": "https://lic.example/a", "content-version": "vor", "delay-in-days": 0,
                 "start": {"date-time": "2013-09-19T00:00:00Z"}}],
    "link": [{"URL": "https://link.example/a", "content-type": "application/pdf",
              "content-version": "vor", "intended-application": "text-mining"}],
    "URL": "https://doi.org/10.1038/nature12373",
    "subject": ["Multidisciplinary"],
    "language": "en",
    "relation": {"is-preprint-of": [
        {"id-type": "doi", "id": "10.1038/pre1", "asserted-by": "publisher"},
        {"id-type": "doi", "id": "10.1038/pre2", "asserted-by": "publisher"},
        {"id-type": "pmid", "id": "123", "asserted-by": "crossref"},
    ]},
    "update-to": [{"DOI": "10.1038/notice1", "type": "retraction", "source": "crossref",
                   "record-id": "7", "updated": {"date-parts": [[2015, 4, 2]]}}],
    "reference": [
        {"key": "ref1", "DOI": "10.1/a", "article-title": "<i>Alpha</i>",
         "journal-title": "J. Alpha", "year": "2001", "volume": "1", "issue": "2",
         "first-page": "3", "edition": "2", "doi-asserted-by": "publisher",
         "ISSN": "https://id.crossref.org/issn/1234-5679"},
        {"key": "ref2", "unstructured": "Beta, <i>J. Beta</i> 4 (2002) 5."},
        {"key": "ref3", "author": "Gamma et al.", "series-title": "S", "volume-title": "V"},
    ],
}


# --- Quirk 4: select= projection, forced DOI, 7-field works list ---------------------------
class QuirkFourSelectProjection(unittest.TestCase):
    def test_fields_projection_forces_doi_first(self):
        _, calls = call_json(
            [ok({"total-results": 1, "items-per-page": 20, "items": []})],
            cx.search_works, query="x", fields=["title", "type"])
        self.assertEqual(query_of(calls)["select"], ["DOI,title,type"])

    def test_doi_listed_by_the_caller_is_not_duplicated(self):
        _, calls = call_json(
            [ok({"total-results": 1, "items-per-page": 20, "items": []})],
            cx.search_works, query="x", fields=["DOI", "title"])
        self.assertEqual(query_of(calls)["select"], ["DOI,title"])

    def test_default_fields_are_the_whole_selectable_set(self):
        _, calls = call_json(
            [ok({"total-results": 1, "items-per-page": 20, "items": []})],
            cx.search_works, query="x")
        self.assertEqual(query_of(calls)["select"], [",".join(cx.SELECTABLE_FIELDS)])
        self.assertEqual(len(cx.SELECTABLE_FIELDS), 20)

    def test_journal_works_list_uses_the_seven_field_select(self):
        journal = {"title": "Nature", "ISSN": ["0028-0836"], "counts": {"total-dois": 2}}
        works = {"total-results": 2, "items-per-page": 10, "items": [
            {"DOI": "10.1/a", "title": ["A"], "type": "journal-article",
             "published": {"date-parts": [[2020, 3, 1]]}, "is-referenced-by-count": 4}]}
        payload, calls = call_json(
            [ok(journal), ok(works)],
            cx.search_journals, issn="0028-0836", include_works=True)
        select = query_of(calls, 1)["select"][0]
        self.assertEqual(select, cx.WORKS_LIST_SELECT)
        self.assertEqual(len(select.split(",")), 7)
        self.assertEqual(payload["recentWorks"][0]["published"], {"year": 2020, "month": 3})

    def test_funder_works_list_uses_the_seven_field_select(self):
        funder = {"id": "100000001", "name": "NSF", "work-count": 2}
        works = {"total-results": 2, "items-per-page": 10, "items": []}
        _, calls = call_json(
            [ok(funder), ok(works)],
            cx.search_funders, funder_doi="100000001", include_works=True)
        self.assertEqual(path_of(calls, 1), "/funders/100000001/works")
        self.assertEqual(query_of(calls, 1)["select"], [cx.WORKS_LIST_SELECT])

    def test_a_narrow_projection_keeps_the_payload_small(self):
        """The reason the projection exists: a bare works page measures megabytes."""
        slim = {"DOI": "10.1038/nature12373", "title": ["A Test Work"]}
        payload, calls = call_json(
            [ok({"total-results": 1, "items-per-page": 20, "items": [slim]})],
            cx.search_works, query="x", fields=["title"])
        self.assertEqual(query_of(calls)["select"], ["DOI,title"])
        self.assertNotIn("abstract", payload["works"][0])
        self.assertLess(len(json.dumps(payload)), 1000)


# --- Quirk 5: cursor semantics and rejection mapping ---------------------------------------
class QuirkFiveCursorSemantics(unittest.TestCase):
    def test_cursor_walk_with_a_query_term_injects_sort_score(self):
        _, calls = call_json(
            [ok({"total-results": 9, "items-per-page": 2, "items": [WORK], "next-cursor": "T"})],
            cx.search_works, query="graphene", cursor="*")
        self.assertEqual(query_of(calls)["sort"], ["score"])
        self.assertNotIn("order", query_of(calls))

    def test_cursor_walk_without_a_query_term_sends_no_sort(self):
        _, calls = call_json(
            [ok({"total-results": 9, "items-per-page": 2, "items": [WORK], "next-cursor": "T"})],
            cx.search_works, filter={"issn": "0028-0836"}, cursor="*")
        self.assertNotIn("sort", query_of(calls))

    def test_explicit_sort_wins_over_the_relevance_walk(self):
        _, calls = call_json(
            [ok({"total-results": 9, "items-per-page": 2, "items": [WORK], "next-cursor": "T"})],
            cx.search_works, query="graphene", cursor="*", sort="published", order="asc")
        self.assertEqual(query_of(calls)["sort"], ["published"])
        self.assertEqual(query_of(calls)["order"], ["asc"])

    def test_empty_page_withholds_the_continuation_token(self):
        payload, _ = call_json(
            [ok({"total-results": 3, "items-per-page": 20, "items": [], "next-cursor": "STALE"})],
            cx.search_works, query="x", cursor="STALE")
        self.assertNotIn("nextCursor", payload)
        self.assertIn("This cursor walk is complete", payload["notice"])
        self.assertIn("nextCursor is withheld on this page", payload["notice"])

    def test_non_empty_page_passes_the_token_through(self):
        payload, _ = call_json(
            [ok({"total-results": 9, "items-per-page": 1, "items": [WORK], "next-cursor": "NEXT"})],
            cx.search_works, query="x", cursor="*")
        self.assertEqual(payload["nextCursor"], "NEXT")

    def test_offset_paging_never_sends_a_cursor(self):
        _, calls = call_json(
            [ok({"total-results": 9, "items-per-page": 1, "items": [WORK]})],
            cx.search_works, query="x", offset=5)
        self.assertNotIn("cursor", query_of(calls))
        self.assertEqual(query_of(calls)["offset"], ["5"])

    def test_offset_zero_is_not_sent(self):
        _, calls = call_json(
            [ok({"total-results": 9, "items-per-page": 1, "items": [WORK]})],
            cx.search_works, query="x", offset=0)
        self.assertNotIn("offset", query_of(calls))

    def test_journal_works_cursor_sorts_by_created_and_offset_by_published(self):
        journal = {"title": "Nature", "ISSN": ["0028-0836"]}
        works = {"total-results": 2, "items-per-page": 10, "items": []}
        _, cursor_calls = call_json([ok(journal), ok(works)], cx.search_journals,
                                    issn="0028-0836", include_works=True, works_cursor="*")
        self.assertEqual(query_of(cursor_calls, 1)["sort"], ["created"])
        self.assertEqual(query_of(cursor_calls, 1)["cursor"], ["*"])
        _, offset_calls = call_json([ok(journal), ok(works)], cx.search_journals,
                                    issn="0028-0836", include_works=True, works_offset=10)
        self.assertEqual(query_of(offset_calls, 1)["sort"], ["published"])
        self.assertEqual(query_of(offset_calls, 1)["offset"], ["10"])

    def test_filter_not_available_maps_to_unknown_filter(self):
        body = json.dumps({"message": [{"type": "filter-not-available", "value": "has_full_text",
                                        "message": "Valid filters for this route are: "
                                                   + ",".join(f"filter{i}" for i in range(200))}]})
        self.assertGreater(len(body), 400)  # academic_http reads only the first 400 bytes
        payload, calls = call_json([http_error(400, body)], cx.search_works, filter={"has_full_text": "true"})
        self.assertEqual(payload["reason"], cx.UNKNOWN_FILTER)
        self.assertEqual(payload["rejected"], [{"type": "filter-not-available", "value": "has_full_text"}])
        self.assertEqual(len(calls), 1)  # 400 is not retryable

    def test_sort_cursor_conflict_maps_to_its_own_reason(self):
        body = json.dumps({"message": [{"type": "sort-criteria-incompatible-with-cursor",
                                        "value": "published"}]})
        payload, _ = call_json([http_error(400, body)], cx.search_works, cursor="*", sort="published")
        self.assertEqual(payload["reason"], cx.SORT_CURSOR_CONFLICT)

    def test_cursor_invalid_on_404_maps_to_invalid_cursor(self):
        body = json.dumps({"message": [{"type": "cursor-invalid", "value": "stale"}]})
        payload, _ = call_json([http_error(404, body)], cx.search_works, cursor="stale")
        self.assertEqual(payload["reason"], cx.INVALID_CURSOR)

    def test_unmapped_rejection_falls_back_to_invalid_parameter(self):
        body = json.dumps({"message": [{"type": "something-new", "value": "v", "message": "nope"}]})
        payload, _ = call_json([http_error(400, body)], cx.search_works, query="x")
        self.assertEqual(payload["reason"], cx.INVALID_PARAMETER)
        self.assertIn('"v" — nope', payload["error"])

    def test_rejection_without_a_parsable_reason_says_so(self):
        payload, _ = call_json([http_error(400, "not json at all")], cx.search_works, query="x")
        self.assertEqual(payload["reason"], cx.INVALID_PARAMETER)
        self.assertEqual(payload["rejected"], [])
        self.assertIn("no reason it could parse", payload["error"])

    def test_plausible_cursor_gets_no_restart_notice(self):
        import base64
        token = base64.b64encode(b"10.1038/nature12373,10.1038/x").decode()
        payload, _ = call_json(
            [ok({"total-results": 9, "items-per-page": 1, "items": [WORK], "next-cursor": "N"})],
            cx.search_works, query="x", cursor=token)
        self.assertNotIn("notice", payload)

    def test_implausible_cursor_warns_without_refusing(self):
        payload, calls = call_json(
            [ok({"total-results": 9, "items-per-page": 1, "items": [WORK], "next-cursor": "N"})],
            cx.search_works, query="x", cursor="bm90LWEtY3Vyc29y")
        self.assertEqual(len(calls), 1)  # the token still reaches Crossref
        self.assertIn("does not resemble a Crossref continuation token", payload["notice"])

    def test_star_cursor_gets_no_restart_notice(self):
        payload, _ = call_json(
            [ok({"total-results": 9, "items-per-page": 1, "items": [WORK], "next-cursor": "N"})],
            cx.search_works, query="x", cursor="*")
        self.assertNotIn("notice", payload)


# --- Quirk 6: ISSN pre-validation, multi-ISSN fan-out, DOI resolver unwrapping --------------
class QuirkSixIssnAndDoiUnwrapping(unittest.TestCase):
    def test_malformed_issn_filter_is_rejected_before_any_request(self):
        payload, calls = call_json([], cx.search_works, filter={"issn": "12-34"})
        self.assertEqual(calls, [])
        self.assertEqual(payload["reason"], cx.INVALID_PARAMETER)
        self.assertEqual(payload["rejected"], [{"type": "issn-not-valid", "value": "12-34"}])
        self.assertIn("NNNN-NNNX", payload["error"])
        self.assertIn("crossref_search_journals", payload["hint"])

    def test_blank_issn_filter_is_dropped_before_it_is_serialized(self):
        """A blank filter value never reaches Crossref, so the blank-ISSN guard cannot fire from here."""
        _, calls = call_json(
            [ok({"total-results": 0, "items-per-page": 20, "items": []})],
            cx.search_works, filter={"issn": "   "})
        self.assertNotIn("filter", query_of(calls))

    def test_blank_issn_guard_names_the_blank_filter(self):
        with self.assertRaises(cx.CrossrefError) as caught:
            cx.assert_issn_filters("issn:   ")
        self.assertEqual(caught.exception.reason, cx.INVALID_PARAMETER)
        self.assertIn('filter "issn" was sent blank', str(caught.exception))

    def test_non_issn_filter_keys_are_not_guarded(self):
        cx.assert_issn_filters("type:journal-article,from-pub-date:2020")

    def test_well_formed_issn_filter_passes_through(self):
        for value in ("0028-0836", "00280836", "0028-083X"):
            with self.subTest(value=value):
                _, calls = call_json(
                    [ok({"total-results": 0, "items-per-page": 20, "items": []})],
                    cx.search_works, filter={"issn": value})
                self.assertEqual(query_of(calls)["filter"], [f"issn:{value}"])

    def test_journal_works_fan_out_over_every_registered_issn(self):
        journal = {"title": "Nature", "ISSN": ["00280836", "1476-4687", "junk"]}
        works = {"total-results": 0, "items-per-page": 10, "items": []}
        _, calls = call_json([ok(journal), ok(works)], cx.search_journals,
                             issn="0028-0836", include_works=True)
        self.assertEqual(query_of(calls, 1)["filter"], ["issn:0028-0836,issn:1476-4687"])

    def test_journal_without_a_usable_issn_skips_the_works_lookup(self):
        payload, calls = call_json([ok({"title": "Unregistered", "ISSN": ["n/a"]})],
                                   cx.search_journals, issn="0028-0836", include_works=True)
        self.assertEqual(len(calls), 1)
        self.assertNotIn("recentWorks", payload)
        self.assertIn("include_works was requested but skipped", payload["notice"])
        self.assertIn("no well-formed ISSN", payload["notice"])

    def test_doi_resolver_prefixes_are_unwrapped(self):
        for given in ("10.1038/nature12373", "https://doi.org/10.1038/nature12373",
                      "http://dx.doi.org/10.1038/nature12373", "doi:10.1038/nature12373",
                      "HTTPS://DOI.ORG/10.1038/nature12373"):
            with self.subTest(given=given):
                _, calls = call_json([ok(WORK)], cx.get_work, given)
                self.assertEqual(path_of(calls), "/works/10.1038%2Fnature12373")

    def test_malformed_doi_is_refused_before_any_request(self):
        for given in ("nature12373", "10.1038", "10.12/x", ""):
            with self.subTest(given=given):
                payload, calls = call_json([], cx.get_work, given)
                self.assertEqual(calls, [])
                self.assertEqual(payload["reason"], cx.INVALID_PARAMETER)

    def test_funder_doi_accepts_bare_id_full_doi_and_resolver(self):
        for given, expected in (("100000001", "/funders/100000001"),
                               ("10.13039/100000001", "/funders/10.13039%2F100000001"),
                               ("https://doi.org/10.13039/100000001", "/funders/10.13039%2F100000001"),
                               ("doi:10.13039/100000001", "/funders/10.13039%2F100000001")):
            with self.subTest(given=given):
                _, calls = call_json([ok({"id": "100000001", "name": "NSF"})],
                                     cx.search_funders, funder_doi=given)
                self.assertEqual(path_of(calls), expected)

    def test_malformed_funder_doi_is_refused_before_any_request(self):
        payload, calls = call_json([], cx.search_funders, funder_doi="10.9999/abc")
        self.assertEqual(calls, [])
        self.assertEqual(payload["reason"], cx.INVALID_PARAMETER)

    def test_reference_issn_uri_is_unwrapped(self):
        payload, _ = call_json([ok(WORK)], cx.get_references, "10.1038/nature12373")
        self.assertEqual(payload["references"][0]["issn"], "1234-5679")


# --- Quirk 7: text pipeline and date chain --------------------------------------------------
class QuirkSevenTextPipeline(unittest.TestCase):
    def test_jats_entities_and_markup_decode_once(self):
        payload, _ = call_json([ok(WORK)], cx.get_work, "10.1038/nature12373")
        self.assertEqual(payload["abstract"], "See Fig. 1 & Table 2.")
        self.assertEqual(payload["title"], "A Test Work")
        self.assertEqual(payload["authors"][0]["affiliation"][0]["name"], "Analytical Engine Co")
        self.assertEqual(payload["authors"][0]["affiliation"][0]["ror"], "ror:1")

    def test_entities_decode_in_a_single_pass(self):
        self.assertEqual(cx.decode_html_entities("&amp;lt;"), "&lt;")
        self.assertEqual(cx.decode_html_entities("&amp;amp;"), "&amp;")

    def test_unknown_named_reference_is_left_as_deposited(self):
        self.assertEqual(cx.decode_html_entities("&Amp; &Eng;"), "&Amp; &Eng;")
        self.assertEqual(cx.decode_html_entities("&amp;"), "&")
        self.assertEqual(cx.decode_html_entities("&copy;"), "©")

    def test_bare_ampersand_is_not_a_reference(self):
        self.assertEqual(cx.decode_html_entities("Q&A and &copy without a semicolon"),
                         "Q&A and &copy without a semicolon")

    def test_invalid_scalar_reference_is_left_as_deposited(self):
        for source in ("&#0;", "&#xD800;", "&#xDFFF;", "&#x110000;"):
            with self.subTest(source=source):
                self.assertEqual(cx.decode_html_entities(source), source)

    def test_named_table_is_the_whatwg_semicolon_set(self):
        self.assertEqual(len(cx._NAMED_REFERENCES), 2125)

    def test_date_chain_stops_at_the_first_missing_component(self):
        self.assertEqual(cx.parse_date_parts({"date-parts": [[2020]]}), {"year": 2020})
        self.assertEqual(cx.parse_date_parts({"date-parts": [[2020, None, 5]]}), {"year": 2020})
        self.assertEqual(cx.parse_date_parts({"date-parts": [[2020, 3, None]]}), {"year": 2020, "month": 3})
        self.assertEqual(cx.parse_date_parts({"date-parts": [[2020, 3, 5]]}),
                         {"year": 2020, "month": 3, "day": 5})
        self.assertIsNone(cx.parse_date_parts({"date-parts": [[None, 3, 5]]}))
        self.assertIsNone(cx.parse_date_parts({"date-parts": [[]]}))
        self.assertIsNone(cx.parse_date_parts({"date-parts": []}))
        self.assertIsNone(cx.parse_date_parts(None))

    def test_date_chain_falls_through_the_source_order(self):
        raw = {"published-print": {"date-parts": [[2019, 1]]},
               "published-online": {"date-parts": [[2018, 12, 31]]}}
        self.assertEqual(cx.resolve_work_date(raw), {"year": 2019, "month": 1})
        self.assertEqual(cx.resolve_work_summary_date(raw), {"year": 2019, "month": 1})

    def test_issued_is_a_work_date_source_but_not_a_summary_source(self):
        raw = {"issued": {"date-parts": [[2017, 6]]}}
        self.assertEqual(cx.resolve_work_date(raw), {"year": 2017, "month": 6})
        self.assertIsNone(cx.resolve_work_summary_date(raw))

    def test_numeric_superscript_becomes_caret_notation(self):
        self.assertEqual(cx.read_numeric_superscripts("<p>10<sup>16</sup> GeV</p>"),
                         "<p>10^{16} GeV</p>")
        self.assertEqual(cx.read_numeric_superscripts("<p>x<sup>2</sup></p>"), "<p>x^2</p>")

    def test_non_numeric_superscript_is_left_alone(self):
        self.assertEqual(cx.read_numeric_superscripts("<p>10<sup>th</sup></p>"),
                         "<p>10<sup>th</sup></p>")

    def test_tex_annotation_wins_over_the_linear_reading(self):
        self.assertEqual(
            cx.mathml_text('<semantics><mrow><mi>x</mi><mo>+</mo><mn>1</mn></mrow>'
                           '<annotation encoding="application/x-tex">x+1</annotation></semantics>'),
            "x+1")

    def test_mathml_without_an_annotation_reads_linearly(self):
        self.assertEqual(cx.mathml_text("<mrow><msup><mi>x</mi><mn>2</mn></msup></mrow>"), "x^2")
        self.assertEqual(cx.mathml_text("<mfrac><mi>a</mi><mi>b</mi></mfrac>"), "a/b")
        self.assertEqual(cx.mathml_text("<msub><mi>a</mi><mi>ij</mi></msub>"), "a_{ij}")
        self.assertEqual(cx.mathml_text("<msqrt><mi>x</mi></msqrt>"), "√(x)")
        self.assertEqual(cx.mathml_text('<mfenced open="[" close="]"><mi>a</mi><mi>b</mi></mfenced>'),
                         "[a,b]")

    def test_double_struck_mathvariant_maps_to_its_own_block(self):
        self.assertEqual(cx.mathml_text('<mi mathvariant="double-struck">R</mi>'), "ℝ")
        self.assertEqual(cx.mathml_text('<mi mathvariant="double-struck">x</mi>'), "𝕩")

    def test_formula_appears_once_whether_tex_or_linear(self):
        for inner in ('<mi>y</mi>', '<semantics><mi>y</mi>'
                                   '<annotation encoding="tex">y</annotation></semantics>'):
            with self.subTest(inner=inner):
                text = cx.normalize_markup_text(f"<p>E = <mml:math>{inner}</mml:math> done</p>")
                self.assertEqual(text, "E = y done")

    def test_alternatives_keeps_the_first_meaningful_branch(self):
        self.assertEqual(
            cx.normalize_markup_text("<alternatives><tex-math>x</tex-math>"
                                     "<mml:math><mi>y</mi></mml:math></alternatives>"), "x")

    def test_link_whose_address_survives_is_unwrapped(self):
        self.assertEqual(
            cx.normalize_reference_text('<ext-link xlink:href="https://e.org/a">https://e.org/a</ext-link>'),
            "https://e.org/a")

    def test_link_whose_address_is_dropped_keeps_its_markup(self):
        source = '<ext-link xlink:href="https://e.org/a">see it</ext-link>'
        self.assertEqual(cx.normalize_reference_text(source), source)

    def test_reference_markup_keeps_an_unlisted_tag_but_abstract_drops_it(self):
        source = "<custom>kept</custom>"
        self.assertEqual(cx.normalize_reference_text(source), "<custom>kept</custom>")
        self.assertEqual(cx.normalize_markup_text(source), "kept")


# --- get_work / get_references -------------------------------------------------------------
class WorkRecord(unittest.TestCase):
    def test_projection_and_author_paging(self):
        payload, _ = call_json([ok(WORK)], cx.get_work, "10.1038/nature12373")
        self.assertEqual(payload["doi"], "10.1038/nature12373")
        self.assertEqual(payload["authorCount"], 3)
        self.assertEqual(len(payload["authors"]), 3)
        self.assertEqual(payload["authors"][2], {"name": "The Consortium", "sequence": "additional"})
        self.assertEqual(payload["editors"], [{"given": "Grace", "family": "Hopper"}])
        self.assertEqual(payload["containerTitle"], "Nature")
        self.assertEqual(payload["containerTitles"], ["Nature", "Nature (London)"])
        self.assertEqual(payload["articleNumber"], "A7")
        self.assertEqual(payload["memberId"], 297)
        self.assertEqual(payload["published"], {"year": 2013, "month": 9, "day": 19})
        self.assertEqual(payload["funders"][0]["ror"], "ror:2")
        self.assertEqual(payload["licenses"][0]["delayInDays"], 0)
        self.assertEqual(payload["links"][0]["intendedApplication"], "text-mining")
        self.assertEqual(payload["issn"], ["0028-0836", "1476-4687"])
        self.assertNotIn("truncated", payload)

    def test_relations_group_by_id_type_and_asserted_by(self):
        payload, _ = call_json([ok(WORK)], cx.get_work, "10.1038/nature12373")
        self.assertEqual(payload["relations"], [
            {"type": "is-preprint-of", "idType": "doi", "assertedBy": "publisher",
             "ids": ["10.1038/pre1", "10.1038/pre2"]},
            {"type": "is-preprint-of", "idType": "pmid", "assertedBy": "crossref",
             "ids": ["123"]},
        ])

    def test_author_page_is_cut_and_disclosed(self):
        payload, _ = call_json([ok(WORK)], cx.get_work, "10.1038/nature12373", limit=2)
        self.assertEqual(len(payload["authors"]), 2)
        self.assertEqual(payload["authorCount"], 3)
        self.assertTrue(payload["truncated"])
        self.assertEqual(payload["shown"], 2)
        self.assertEqual(payload["cap"], 2)
        self.assertEqual(payload["nextOffset"], 2)
        self.assertIn("Showing authors 1–2 of 3", payload["notice"])

    def test_limit_above_the_cap_is_clamped_and_disclosed(self):
        payload, _ = call_json([ok(WORK)], cx.get_work, "10.1038/nature12373", limit=50_000)
        self.assertNotIn("truncated", payload)  # 3 authors do not fill a 10,000-row page
        self.assertIn(f"limit 50000 is above the per-call cap of {cx.GET_WORK_LIMIT_CAP}",
                      payload["notice"])

    def test_offset_past_the_end_reports_the_total(self):
        payload, _ = call_json([ok(WORK)], cx.get_work, "10.1038/nature12373", offset=9)
        self.assertEqual(payload["authors"], [])
        self.assertEqual(payload["authorCount"], 3)
        self.assertIn("Offset 9 is past the end of this author list (3 authors)", payload["notice"])

    def test_work_without_authors_omits_the_author_block(self):
        payload, _ = call_json([ok({"DOI": "10.1038/a", "title": ["T"]})], cx.get_work, "10.1038/a")
        self.assertEqual(payload["title"], "T")
        self.assertNotIn("authors", payload)
        self.assertNotIn("authorCount", payload)
        self.assertNotIn("offset", payload)

    def test_update_notice_names_the_notice_doi(self):
        payload, _ = call_json([ok(WORK)], cx.get_work, "10.1038/nature12373")
        self.assertEqual(payload["updateTo"][0]["recordId"], "7")
        self.assertEqual(payload["updateTo"][0]["updated"], {"year": 2015, "month": 4, "day": 2})
        self.assertNotIn("updatedBy", payload)
        self.assertNotIn("notice", payload)  # keyed on updatedBy alone

    def test_updated_by_names_the_separate_notice(self):
        raw = dict(WORK, **{"updated-by": [
            {"DOI": "10.1038/notice9", "type": "retraction", "source": "crossref"},
            {"DOI": "10.1038/notice9", "type": "retraction", "source": "publisher"}]})
        payload, _ = call_json([ok(raw)], cx.get_work, "10.1038/nature12373")
        self.assertEqual(payload["updatedBy"][0]["doi"], "10.1038/notice9")
        self.assertIn("Crossref records updates to this work: retraction (crossref, publisher).",
                      payload["notice"])
        self.assertIn("updatedBy names each notice DOI", payload["notice"])

    def test_in_place_update_says_there_is_nothing_to_fetch(self):
        raw = dict(WORK, **{"updated-by": [
            {"DOI": "10.1038/NATURE12373", "type": "correction", "source": "crossref"}]})
        payload, _ = call_json([ok(raw)], cx.get_work, "10.1038/nature12373")
        self.assertIn("Every entry names this work's own DOI", payload["notice"])

    def test_missing_doi_reports_the_not_found_reason(self):
        payload, _ = call_json([http_error(404, "{}")], cx.get_work, "10.1038/nope")
        self.assertEqual(payload["reason"], "doi_not_found")
        self.assertEqual(payload["doi"], "10.1038/nope")
        self.assertIn("registered with another agency", payload["hint"])

    def test_references_page_and_continue(self):
        payload, _ = call_json([ok(WORK)], cx.get_references, "10.1038/nature12373", limit=2)
        self.assertEqual(payload["referenceCount"], 3)
        self.assertEqual(len(payload["references"]), 2)
        self.assertEqual(payload["references"][0]["articleTitle"], "Alpha")
        self.assertEqual(payload["references"][0]["firstPage"], "3")
        self.assertEqual(payload["references"][1]["unstructured"], "Beta, J. Beta 4 (2002) 5.")
        self.assertEqual(payload["nextOffset"], 2)
        self.assertIn("Showing references 1–2 of 3", payload["notice"])

    def test_references_past_the_end_are_empty_and_say_so(self):
        payload, _ = call_json([ok(WORK)], cx.get_references, "10.1038/nature12373", offset=9)
        self.assertEqual(payload["references"], [])
        self.assertEqual(payload["referenceCount"], 3)
        self.assertIn("Offset 9 is past the end of this reference list (3 references)",
                      payload["notice"])

    def test_work_without_references_says_so(self):
        payload, _ = call_json([ok({"DOI": "10.1038/a"})], cx.get_references, "10.1038/a")
        self.assertEqual(payload["references"], [])
        self.assertEqual(payload["referenceCount"], 0)
        self.assertIn("No reference list indexed for this work", payload["notice"])

    def test_reference_limit_above_the_cap_is_clamped_and_disclosed(self):
        payload, _ = call_json([ok(WORK)], cx.get_references, "10.1038/nature12373", limit=9_000)
        self.assertNotIn("truncated", payload)
        self.assertIn("limit 9000 is above the per-call cap of 2500", payload["notice"])


# --- search_works / search_journals / search_funders ---------------------------------------
class SearchProjections(unittest.TestCase):
    def test_blank_terms_warn_that_nothing_was_sent(self):
        payload, calls = call_json(
            [ok({"total-results": 188_000_000, "items-per-page": 20, "items": [WORK]})],
            cx.search_works, query="   ", filter={"issn": " "})
        self.assertNotIn("query", query_of(calls))
        self.assertNotIn("filter", query_of(calls))
        self.assertIn("Every search term supplied was blank", payload["notice"])
        self.assertIn("188000000 records", payload["notice"])

    def test_offset_at_the_ceiling_is_refused(self):
        payload, calls = call_json([], cx.search_works, query="x", offset=10_000)
        self.assertEqual(calls, [])
        self.assertEqual(payload["reason"], "offset_too_large")
        self.assertEqual(payload["offset"], 10_000)

    def test_cursor_and_offset_conflict(self):
        payload, calls = call_json([], cx.search_works, query="x", cursor="*", offset=20)
        self.assertEqual(calls, [])
        self.assertEqual(payload["reason"], "cursor_offset_conflict")

    def test_window_cut_discloses_the_cursor_route(self):
        payload, _ = call_json(
            [ok({"total-results": 50_000, "items-per-page": 1, "items": [WORK]})],
            cx.search_works, query="x", offset=9_999, rows=20)
        self.assertIn("would pass the ~10000 limit", payload["notice"])
        self.assertIn('cursor="*"', payload["notice"])

    def test_rows_above_the_cap_are_clamped_with_a_continuation(self):
        payload, calls = call_json(
            [ok({"total-results": 1000, "items-per-page": 250, "items": [WORK]})],
            cx.search_works, query="x", rows=500)
        self.assertEqual(query_of(calls)["rows"], ["250"])
        self.assertIn("rows 500 is above the per-call cap of 250", payload["notice"])
        self.assertIn("Pass offset=1 for the next page", payload["notice"])

    def test_author_cap_is_disclosed(self):
        payload, _ = call_json(
            [ok({"total-results": 1, "items-per-page": 20, "items": [WORK]})],
            cx.search_works, query="x", author_limit=2)
        self.assertEqual(len(payload["works"][0]["authors"]), 2)
        self.assertEqual(payload["works"][0]["authorCount"], 3)
        self.assertTrue(payload["truncated"])
        self.assertEqual(payload["cap"], 2)
        self.assertIn("Author lists were capped at 2 per work", payload["notice"])
        self.assertIn("1 of the 1 work on this page carries", payload["notice"])

    def test_empty_result_set_says_nothing_matched(self):
        payload, _ = call_json(
            [ok({"total-results": 0, "items-per-page": 20, "items": []})], cx.search_works, query="zzz")
        self.assertEqual(payload["returned"], 0)
        self.assertIn("No results matched the query", payload["notice"])

    def test_offset_past_the_end_of_a_result_set(self):
        payload, _ = call_json(
            [ok({"total-results": 5, "items-per-page": 20, "items": []})],
            cx.search_works, query="x", offset=50)
        self.assertIn("Offset 50 is past the end of this result list — 5 records matched",
                      payload["notice"])

    def test_issn_lookup_projects_the_journal_and_its_year_breakdown(self):
        journal = {"title": "Nature", "ISSN-L": "0028-0836", "ISSN": ["0028-0836", "1476-4687"],
                   "issn-type": [{"value": "0028-0836", "type": "print"},
                                 {"value": "1476-4687", "type": "electronic"}],
                   "publisher": "Springer", "subjects": [{"name": "Multidisciplinary"}],
                   "counts": {"total-dois": 300_000, "current-dois": 10_000, "backfile-dois": 290_000},
                   "coverage": {"references-current": 0.9, "references-backfile": 0.5,
                                "abstracts-current": 0.1, "odd-key": 1},
                   "breakdowns": {"dois-by-issued-year": [[2021, 5], [2019, 7]]}}
        payload, calls = call_json([ok(journal)], cx.search_journals, issn="0028-0836")
        self.assertEqual(path_of(calls), "/journals/0028-0836")
        self.assertEqual(payload["journalCount"], 1)
        self.assertEqual(payload["journalsTotal"], 1)
        self.assertEqual(payload["journals"][0]["issnTypes"][0], {"value": "0028-0836", "type": "print"})
        self.assertEqual(payload["journals"][0]["totalDois"], 300_000)
        self.assertEqual(payload["journals"][0]["coverage"], [
            {"category": "abstracts", "current": 0.1},
            {"category": "references", "current": 0.9, "backfile": 0.5},
        ])
        self.assertEqual(payload["journals"][0]["doisByYear"],
                         [{"year": 2019, "count": 7}, {"year": 2021, "count": 5}])

    def test_year_breakdown_is_omitted_for_a_title_query(self):
        journal = {"title": "Nature", "breakdowns": {"dois-by-issued-year": [[2021, 5]]}}
        payload, _ = call_json([ok({"total-results": 1, "items": [journal]})],
                               cx.search_journals, query="nature")
        self.assertNotIn("doisByYear", payload["journals"][0])

    def test_title_query_pages_with_next_offset(self):
        journals = {"total-results": 30, "items": [{"title": f"J{i}"} for i in range(10)]}
        payload, _ = call_json([ok(journals)], cx.search_journals, query="j", rows=10)
        self.assertEqual(payload["journalCount"], 10)
        self.assertEqual(payload["journalsTotal"], 30)
        self.assertEqual(payload["nextOffset"], 10)

    def test_ambiguous_journal_blocks_include_works(self):
        journals = {"total-results": 2, "items": [
            {"title": "Nature", "ISSN": ["0028-0836"]},
            {"title": "Nature Physics", "ISSN": ["1745-2473"]}]}
        payload, calls = call_json([ok(journals)], cx.search_journals,
                                   query="nature", include_works=True)
        self.assertEqual(len(calls), 1)  # no works lookup was attempted
        self.assertEqual(payload["reason"], "ambiguous_journal")
        self.assertEqual(payload["matchedTotal"], 2)
        self.assertEqual(payload["candidates"][0], {"title": "Nature", "issn": "0028-0836"})
        self.assertIn("Re-run with issn set to one of those ISSNs", payload["error"])

    def test_works_cursor_and_works_offset_conflict(self):
        payload, calls = call_json([], cx.search_journals, issn="0028-0836",
                                   include_works=True, works_cursor="*", works_offset=10)
        self.assertEqual(calls, [])
        self.assertEqual(payload["reason"], "works_cursor_offset_conflict")

    def test_works_offset_at_the_ceiling_is_refused(self):
        payload, calls = call_json([], cx.search_journals, issn="0028-0836",
                                   include_works=True, works_offset=10_000)
        self.assertEqual(calls, [])
        self.assertEqual(payload["reason"], "works_offset_too_large")

    def test_issn_not_found(self):
        payload, _ = call_json([http_error(404, "{}")], cx.search_journals, issn="9999-9999")
        self.assertEqual(payload["reason"], "issn_not_found")

    def test_malformed_issn_argument_is_refused_before_any_request(self):
        payload, calls = call_json([], cx.search_journals, issn="12-34")
        self.assertEqual(calls, [])
        self.assertEqual(payload["reason"], cx.INVALID_PARAMETER)

    def test_funder_doi_lookup_and_deprecation_notice(self):
        funder = {"id": "100000001", "name": "Old NSF", "alt-names": ["NSF  (old)"],
                  "location": "United States", "uri": "https://nsf.example",
                  "work-count": 12, "replaced-by": ["100000002"],
                  "replaces": ["100000000"], "descendants": ["100000003"]}
        payload, calls = call_json([ok(funder)], cx.search_funders, funder_doi="100000001")
        self.assertEqual(payload["funders"][0]["altNames"], ["NSF (old)"])
        self.assertEqual(payload["funders"][0]["country"], "United States")
        self.assertEqual(payload["funders"][0]["worksCount"], 12)
        self.assertEqual(payload["funders"][0]["descendants"], ["100000003"])
        self.assertIn("deprecated in the Crossref Funder Registry", payload["notice"])
        self.assertIn("100000002", payload["notice"])
        self.assertIn("was not redirected", payload["notice"])
        self.assertEqual(len(calls), 1)

    def test_descendants_are_omitted_for_a_name_query(self):
        funder = {"id": "100000001", "name": "NSF", "descendants": ["100000003"]}
        payload, _ = call_json([ok({"total-results": 1, "items": [funder]})],
                               cx.search_funders, query="nsf")
        self.assertNotIn("descendants", payload["funders"][0])

    def test_ambiguous_funder_blocks_include_works(self):
        funders = {"total-results": 2, "items": [{"id": "1", "name": "A"}, {"id": "2", "name": "B"}]}
        payload, calls = call_json([ok(funders)], cx.search_funders, query="x", include_works=True)
        self.assertEqual(len(calls), 1)
        self.assertEqual(payload["reason"], "ambiguous_funder")

    def test_funder_not_found(self):
        payload, _ = call_json([http_error(404, "{}")], cx.search_funders, funder_doi="999999999")
        self.assertEqual(payload["reason"], "funder_not_found")

    def test_funder_works_overshoot_names_the_empty_registry(self):
        funder = {"id": "100000001", "name": "NSF"}
        works = {"total-results": 0, "items-per-page": 10, "items": []}
        payload, _ = call_json([ok(funder), ok(works)], cx.search_funders,
                               funder_doi="100000001", include_works=True, works_offset=5)
        self.assertIn("it has no works registered against this funder in Crossref", payload["notice"])


# --- get_member / get_prefix ---------------------------------------------------------------
class MembersAndPrefixes(unittest.TestCase):
    MEMBER = {
        "id": 297, "primary-name": "Springer  Science &amp; Business Media",
        "names": ["Springer Science & Business Media", "Springer", "Springer"],
        "location": "Berlin,  Germany", "prefixes": ["10.1038", "10.1007"],
        "counts": {"total-dois": 9, "current-dois": 4, "backfile-dois": 5},
        "counts-type": {"all": {"journal-article": 8, "book-chapter": 1, "posted-content": 0}},
        "coverage": {"references-current": 0.9, "references-backfile": 0.5},
        "flags": {"deposits": True, "deposits-articles": False},
    }

    def test_member_projection_dedupes_the_primary_name(self):
        payload, calls = call_json([ok(self.MEMBER)], cx.get_member, 297)
        self.assertEqual(path_of(calls), "/members/297")
        self.assertEqual(payload["id"], 297)
        self.assertEqual(payload["primaryName"], "Springer Science & Business Media")
        self.assertEqual(payload["names"], ["Springer"])
        self.assertEqual(payload["location"], "Berlin, Germany")
        self.assertEqual(payload["prefixes"], ["10.1038", "10.1007"])
        self.assertEqual(payload["counts"], {"totalDois": 9, "currentDois": 4, "backfileDois": 5})
        self.assertEqual(payload["worksByType"],
                         [{"type": "journal-article", "count": 8}, {"type": "book-chapter", "count": 1}])
        self.assertEqual(payload["coverage"],
                         [{"category": "references", "current": 0.9, "backfile": 0.5}])
        self.assertIs(payload["deposits"], True)
        self.assertIs(payload["depositsArticles"], False)

    def test_member_not_found(self):
        payload, _ = call_json([http_error(404, "{}")], cx.get_member, 999999)
        self.assertEqual(payload["reason"], "member_not_found")
        self.assertEqual(payload["memberId"], 999999)

    def test_member_id_must_be_a_positive_integer(self):
        payload, calls = call_json([], cx.get_member, 0)
        self.assertEqual(calls, [])
        self.assertEqual(payload["reason"], cx.INVALID_PARAMETER)

    def test_prefix_resolves_owner_and_member_id(self):
        raw = {"prefix": "https://api.crossref.org/prefixes/10.1038",
               "name": "Springer Science &amp; Business Media",
               "member": "https://api.crossref.org/members/297"}
        payload, calls = call_json([ok(raw)], cx.get_prefix, "10.1038")
        self.assertEqual(path_of(calls), "/prefixes/10.1038")
        self.assertEqual(payload, {"prefix": "10.1038",
                                   "ownerName": "Springer Science & Business Media",
                                   "memberId": 297})

    def test_prefix_falls_back_to_the_requested_value(self):
        payload, _ = call_json([ok({"name": "X", "member": "https://api.crossref.org/members/7/"})],
                               cx.get_prefix, "10.1038")
        self.assertEqual(payload["prefix"], "10.1038")
        self.assertEqual(payload["memberId"], 7)

    def test_prefix_rejects_a_suffix(self):
        payload, calls = call_json([], cx.get_prefix, "10.1038/nature12373")
        self.assertEqual(calls, [])
        self.assertEqual(payload["reason"], cx.INVALID_PARAMETER)
        self.assertIn('Pass the registrant prefix only', payload["error"])

    def test_prefix_not_found(self):
        payload, _ = call_json([http_error(404, "{}")], cx.get_prefix, "10.9999")
        self.assertEqual(payload["reason"], "prefix_not_found")
        self.assertEqual(payload["prefix"], "10.9999")


# --- Reviewed probe regressions ------------------------------------------------------------
class ReviewedRegressions(unittest.TestCase):
    def test_200_without_a_message_key_reports_malformed(self):
        payload, _ = call_json([FakeResponse({"status": "ok"})], cx.search_works, query="x")
        self.assertEqual(payload["reason"], cx.MALFORMED_RESPONSE)

    def test_malformed_list_message_shapes_are_rejected(self):
        for message in ({"total-results": 3, "items": None},
                        {"items": []},
                        {"total-results": "3", "items": []}):
            with self.subTest(message=message):
                payload, _ = call_json([ok(message)], cx.search_works, query="x")
                self.assertEqual(payload["reason"], cx.MALFORMED_RESPONSE)
                self.assertNotIn("notice", payload)

    def test_empty_message_on_a_single_record_lookup_is_rejected(self):
        lookups = (
            (cx.get_work, ("10.1038/a",), {}),
            (cx.get_member, (1,), {}),
            (cx.get_prefix, ("10.1038",), {}),
            (cx.search_journals, (), {"issn": "0028-0836"}),
            (cx.search_funders, (), {"funder_doi": "100000001"}),
        )
        for fn, args, kwargs in lookups:
            with self.subTest(tool=fn.__name__):
                payload, _ = call_json([ok({})], fn, *args, **kwargs)
                self.assertEqual(payload["reason"], cx.MALFORMED_RESPONSE)

    def test_nested_numeric_superscripts_both_convert(self):
        self.assertEqual(cx.read_numeric_superscripts("x<sup>1<sup>2</sup></sup>y"),
                         "x^{1^2}y")

    def test_deep_and_alias_superscript_nesting(self):
        cases = {
            "<sup>1<sup>2<sup>3</sup></sup></sup>": "^{1^{2^3}}",
            "<sup><sup>1<sup>2<sup>3</sup></sup></sup></sup>": "^{^{1^{2^3}}}",
            "<sup><superscript>1</superscript></sup>": "^{^1}",
            "<sup>1<sup>2</sup>3</sup>": "^{1^23}",
            "<sup><sup>1</sup>2</sup>": "^{^12}",
            "<sup>1</sup><superscript>2</superscript>": "^1^2",
            "10 <sup>16</sup> GeV": "10^{16} GeV",
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(cx.read_numeric_superscripts(raw), expected)

    def test_invalid_outer_superscript_keeps_inner_valid_superscript_conversion(self):
        self.assertEqual(cx.read_numeric_superscripts("<sup>bad<sup>2</sup></sup>"),
                         "<sup>bad^2</sup>")
        self.assertEqual(cx.read_numeric_superscripts("<sup><sup>2</sup>"),
                         "<sup>^2")

    def test_many_sibling_superscripts_convert_exactly(self):
        n = 2000
        raw = "<p>" + "".join(f"x<sup>{i}</sup>" for i in range(n)) + "</p>"
        expected = "<p>" + "".join(
            f"x^{i}" if len(str(i)) == 1 else f"x^{{{i}}}" for i in range(n)) + "</p>"
        self.assertEqual(cx.read_numeric_superscripts(raw), expected)

    def test_inline_markup_does_not_split_a_word(self):
        self.assertEqual(cx.strip_markup("un<i>believ</i>able", "block"), "unbelievable")

    def test_unmatched_closing_tags_are_processed_by_verdict(self):
        self.assertEqual(cx.normalize_markup_text("A </i> B"), "A B")
        self.assertEqual(cx.normalize_markup_text("10 m</sup>"), "10 m")

    def test_null_entries_in_upstream_arrays_do_not_crash(self):
        raw = {"DOI": "10.1038/a", "title": [None], "container-title": [None],
               "author": [None], "editor": [None], "funder": [None], "license": [None],
               "link": [None], "subject": [None], "update-to": [None],
               "relation": {"is-preprint-of": [None]}}
        payload, _ = call_json([ok(raw)], cx.get_work, "10.1038/a")
        self.assertNotIn("error", payload)
        self.assertNotIn("title", payload)
        self.assertNotIn("containerTitle", payload)

        references, _ = call_json([ok({"DOI": "10.1038/a", "reference": [None]})],
                                  cx.get_references, "10.1038/a")
        self.assertEqual(references["references"], [])
        self.assertEqual(references["referenceCount"], 0)

        summary, _ = call_json(
            [ok({"total-results": 1, "items-per-page": 20,
                 "items": [{"DOI": "10.1038/a", "title": [None], "container-title": [None],
                            "author": [None]}]})],
            cx.search_works, query="x")
        self.assertNotIn("error", summary)
        self.assertNotIn("title", summary["works"][0])
        self.assertNotIn("containerTitle", summary["works"][0])

        journal, _ = call_json(
            [ok({"title": "Nature", "ISSN": ["0028-0836"],
                 "subjects": [{"name": None}], "issn-type": [None]})],
            cx.search_journals, issn="0028-0836")
        self.assertNotIn("error", journal)
        self.assertNotIn("subjects", journal["journals"][0])

    def test_funder_include_works_without_an_id_says_it_was_skipped(self):
        payload, calls = call_json(
            [ok({"total-results": 1, "items": [{"name": "Nameless"}]})],
            cx.search_funders, query="nameless", include_works=True)
        self.assertEqual(len(calls), 1)
        self.assertIn("include_works was requested but skipped", payload["notice"])

    def test_huge_numeric_entity_reference_is_left_as_deposited(self):
        decimal = "&#" + "1" * 4400 + ";"
        hexadecimal = "&#x" + "f" * 4400 + ";"
        self.assertEqual(cx.decode_html_entities(decimal), decimal)
        self.assertEqual(cx.decode_html_entities(hexadecimal), hexadecimal)

    def test_query_with_issn_or_funder_doi_is_rejected(self):
        payload, calls = call_json([], cx.search_journals, query="nature", issn="0028-0836")
        self.assertEqual(calls, [])
        self.assertEqual(payload["reason"], cx.INVALID_PARAMETER)
        payload, calls = call_json([], cx.search_funders, query="nsf",
                                   funder_doi="100000001")
        self.assertEqual(calls, [])
        self.assertEqual(payload["reason"], cx.INVALID_PARAMETER)

    def test_query_conflict_errors_say_cannot_be_combined_not_ignored(self):
        payload, calls = call_json([], cx.search_journals, query="nature", issn="0028-0836")
        self.assertEqual(calls, [])
        self.assertEqual(payload["reason"], cx.INVALID_PARAMETER)
        self.assertIn("cannot be supplied together", payload["error"])
        payload, calls = call_json([], cx.search_funders, query="nsf",
                                   funder_doi="100000001")
        self.assertEqual(calls, [])
        self.assertEqual(payload["reason"], cx.INVALID_PARAMETER)
        self.assertIn("cannot be supplied together", payload["error"])


# --- Failure envelope ----------------------------------------------------------------------
class FailureEnvelope(unittest.TestCase):
    def test_html_body_is_an_upstream_outage(self):
        payload, _ = call_json([FakeResponse("<!DOCTYPE html><html><body>maintenance</body></html>")],
                               cx.search_works, query="x")
        self.assertEqual(payload["reason"], cx.UPSTREAM_UNAVAILABLE)
        self.assertIn("HTML instead of JSON", payload["error"])

    def test_empty_body_is_an_upstream_outage(self):
        payload, _ = call_json([FakeResponse(b"   \n  ")], cx.search_works, query="x")
        self.assertEqual(payload["reason"], cx.UPSTREAM_UNAVAILABLE)
        self.assertIn("empty body", payload["error"])

    def test_non_json_body_is_malformed(self):
        payload, _ = call_json([FakeResponse("this is not json")], cx.search_works, query="x")
        self.assertEqual(payload["reason"], cx.MALFORMED_RESPONSE)

    def test_server_error_retries_then_passes_the_house_envelope_through(self):
        payload, calls = call_json([http_error(503, "upstream down")], cx.search_works, query="x")
        self.assertEqual(len(calls), 3)
        self.assertEqual(payload["status"], 503)
        self.assertIs(payload["retryable"], True)
        self.assertIn("upstream down", payload["error"])
        self.assertNotIn("reason", payload)

    def test_network_error_passes_the_house_envelope_through(self):
        payload, calls = call_json([network_error("timed out")], cx.search_works, query="x")
        self.assertEqual(len(calls), 3)
        self.assertIsNone(payload["status"])
        self.assertIs(payload["retryable"], True)

    def test_unexpected_failure_is_reported_without_a_stack_trace(self):
        payload, _ = call_json([FakeResponse('{"message": "not an object"}')], cx.search_works,
                               query="x")
        self.assertIn("error", payload)

    def test_credential_material_is_not_echoed_back(self):
        payload, _ = call_json([http_error(500, '{"token":"secret-value"}')], cx.search_works, query="x")
        self.assertNotIn("secret-value", json.dumps(payload))


if __name__ == "__main__":
    unittest.main()
