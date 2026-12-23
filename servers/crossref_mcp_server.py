#!/usr/bin/env python3
"""Crossref adapter: works, references, journals, funders, members and prefixes.

Ports @cyanheads/crossref-mcp-server (Apache-2.0). Node returned a structured payload plus a
markdown rendering; every backend in this release returns one JSON string, so the markdown
surface is dropped and the enrichment fields (notices, continuation offsets, caps) are flattened
onto the payload. academic_http owns retry, timeout, deadline and redaction — including the
polite-pool User-Agent, which already carries the unified contact email — while this adapter owns
Crossref's text normalization, its rejection vocabulary and its pagination ceilings.

shortcut: the 400-rejection body is read from academic_http's 400-byte error detail, so a
`filter-not-available` entry keeps its type and value but loses the "did you mean" suggestion,
whose valid-filter list does not fit in the prefix.
"""

import base64
import binascii
import json
import re
import urllib.parse
from html.entities import html5 as _HTML5
from typing import Literal

from academic_http import HttpError, begin_call, fetch, scrub_error
from mcp.server.fastmcp import FastMCP


mcp = FastMCP("crossref", log_level="ERROR")

BASE_URL = "https://api.crossref.org"

# --- Page-size ceilings (page-size.js) ---
ROWS_CEILING = 1000
ENTRY_LIMIT_CEILING = 100_000
SEARCH_WORKS_ROWS_CAP = 250
SEARCH_JOURNALS_ROWS_CAP = 500
SEARCH_WORKS_AUTHOR_LIMIT_CAP = 500
GET_WORK_LIMIT_CAP = 10_000
GET_REFERENCES_LIMIT_CAP = 2500

# --- Offset ceilings (crossref-service.js) ---
NAME_SEARCH_OFFSET_CAP = 100_000
WORKS_OFFSET_CAP = 10_000
SEARCH_WORKS_OFFSET_CAP = 10_000

WORKS_LIST_SELECT = "DOI,title,type,published,published-print,published-online,is-referenced-by-count"

SELECTABLE_FIELDS = (
    "DOI", "title", "type", "author", "published", "published-print", "published-online",
    "container-title", "publisher", "member", "is-referenced-by-count", "score", "abstract",
    "volume", "issue", "page", "article-number", "ISSN", "updated-by", "update-to",
)

SelectField = Literal[
    "DOI", "title", "type", "author", "published", "published-print", "published-online",
    "container-title", "publisher", "member", "is-referenced-by-count", "score", "abstract",
    "volume", "issue", "page", "article-number", "ISSN", "updated-by", "update-to",
]
SortField = Literal[
    "", "relevance", "score", "is-referenced-by-count", "published", "published-print",
    "published-online", "deposited", "indexed", "created", "updated", "references-count",
]
SortOrder = Literal["", "asc", "desc"]

# --- Error reasons (upstream-errors.js) ---
UPSTREAM_UNAVAILABLE = "UPSTREAM_UNAVAILABLE"
MALFORMED_RESPONSE = "MALFORMED_RESPONSE"
INVALID_PARAMETER = "INVALID_PARAMETER"
UNKNOWN_FILTER = "UNKNOWN_FILTER"
SORT_CURSOR_CONFLICT = "SORT_CURSOR_CONFLICT"
INVALID_CURSOR = "INVALID_CURSOR"

_REJECTION_REASONS = {
    "filter-not-available": UNKNOWN_FILTER,
    "sort-criteria-incompatible-with-cursor": SORT_CURSOR_CONFLICT,
    "cursor-invalid": INVALID_CURSOR,
}

_CURSOR_RESTART_NOTICE = (
    "The supplied cursor does not resemble a Crossref continuation token. Crossref may have "
    "restarted the walk at the first page; compare these records with the previous page and "
    "continue with the returned token, or restart explicitly with \"*\"."
)


class CrossrefError(Exception):
    """A contract-level failure: a rejected request, a guard, or a response Crossref should not have sent."""

    def __init__(self, message, *, reason, data=None, hint=None):
        super().__init__(message)
        self.reason = reason
        self.data = data or {}
        self.hint = hint


class _NotFound(Exception):
    """A single-record path answered 404. Each caller names its own not-found reason."""


# --- JavaScript-compatible character classes -----------------------------------------------
# JS \s folds U+FEFF and omits \x1c-\x1f and \x85; JS \w is ASCII-only without the /u flag. The
# tag shape, the whitespace collapse and the blank-input reads all depend on both.
_JS_SPACE = (
    "\t\n\v\f\r \xa0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009"
    "\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
)
_JS_SPACE_SET = frozenset(_JS_SPACE)
_WS = "".join(f"\\u{ord(c):04x}" for c in _JS_SPACE)
_S = f"[{_WS}]"
_NOT_S = f"[^{_WS}]"
_W = "A-Za-z0-9_"

TAG_ATTRIBUTES = (
    "(?:" + _S + "+[A-Za-z_:][" + _W + ".:-]*" + _S + "*=" + _S + "*"
    + '(?:"[^"]*"|\'[^\']*\'|[^' + _WS + '<>"\']+))*' + _S + "*"
)
TAG = re.compile(
    "<(\\/?)(?:[A-Za-z][" + _W + ".-]*:)?([A-Za-z][" + _W + ".-]*)" + TAG_ATTRIBUTES + "(\\/?)>"
)
_JS_SPACE_RUN = re.compile(_S + "+")
_NOT_JS_SPACE = re.compile(_NOT_S)
_HTML_LEAD = re.compile("^" + _S + "*<(!DOCTYPE" + _S + "+html|html(?:" + _S + "|>))", re.I)

LINK_ELEMENTS = ("ext-link", "uri", "a")
INLINE_ELEMENTS = frozenset({
    "article-title", "given-names", "person-group", "string-name", "surname", "italic", "strong",
    "collab", "small", "bold", "fname", "span", "etal", "scp", "em", "sc", "i", "b", "u",
})
BLOCK_ELEMENTS = frozenset({"disp-formula", "refersplit", "br", "p"})
TIGHT_ELEMENTS = frozenset({
    "inline-formula", "ref_formula", "superscript", "subscript", "tex-math", "formula", "stack",
    "sub", "sup", "inf", "tex",
})

ELEMENT_VERDICTS = {}
for _name in LINK_ELEMENTS:
    ELEMENT_VERDICTS[_name] = "keep"
for _name in TIGHT_ELEMENTS:
    ELEMENT_VERDICTS[_name] = "tight"
for _name in INLINE_ELEMENTS:
    ELEMENT_VERDICTS[_name] = "inline"
for _name in BLOCK_ELEMENTS:
    ELEMENT_VERDICTS[_name] = "block"


def _region(names, opener_tail):
    prefix = "(?:[A-Za-z][" + _W + ".-]*:)?"
    return (
        re.compile("<" + prefix + "(?:" + names + r")\b" + opener_tail + ">", re.I),
        re.compile("</" + prefix + "(?:" + names + ")" + _S + "*>", re.I),
    )


MATHML = _region("math", "[^<>]*")
ALTERNATIVES = _region("alternatives", TAG_ATTRIBUTES)
CITATION = _region("mixed-citation|element-citation|nlm-citation|citation", TAG_ATTRIBUTES)

_HREF_ATTRIBUTE = re.compile(
    _S + "(?:[A-Za-z][" + _W + ".-]*:)?href" + _S + "*=" + _S + "*"
    + '(?:"([^"]*)"|\'([^\']*)\'|([^' + _WS + '>"\']+))',
    re.I,
)
_URI_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:(?://)?")
_LINK_CLOSERS = {
    name: re.compile("</(?:[A-Za-z][" + _W + ".-]*:)?" + name + _S + "*>", re.I)
    for name in LINK_ELEMENTS
}
_WORD_CHAR = re.compile(r"[^\W_]")
_SENTENCE_END = re.compile(r"[.:?!]")
_NON_NUMERIC = re.compile(r"[^0-9+.−-]")


# --- Character references (html-entities.js) ------------------------------------------------
# The WHATWG semicolon-terminated set only: a bare `&` in deposited citation text is an ampersand
# somebody typed far more often than the head of a reference. An unknown terminated name is left
# exactly as deposited.
_NAMED_REFERENCES = {key[:-1]: value for key, value in _HTML5.items() if key.endswith(";")}
_CHARACTER_REFERENCE = re.compile(r"&(?:#([0-9]+)|#[xX]([0-9a-fA-F]+)|([A-Za-z][A-Za-z0-9]*));")


def decode_html_entities(raw):
    """One pass, so `&amp;lt;` decodes to `&lt;` and never to `<`."""
    if "&" not in raw:
        return raw
    return _CHARACTER_REFERENCE.sub(_decode_reference, raw)


def _decode_reference(match):
    reference, decimal, hexadecimal, name = match.group(0), match.group(1), match.group(2), match.group(3)
    if name is not None:
        return _NAMED_REFERENCES.get(name, reference)
    digits = decimal if decimal is not None else hexadecimal
    if digits is None:
        return reference
    # Capped before int(): a multi-thousand-digit reference is out of range, and int() refuses it.
    significant = digits.lstrip("0")
    if not significant or len(significant) > 7:
        return reference
    code_point = int(significant, 10 if decimal is not None else 16)
    # Zero, past the last code point, or half of a surrogate pair: left as deposited rather than
    # replaced with U+FFFD, because a lone surrogate reaching the payload is a serialization hazard.
    if code_point < 1 or code_point > 0x10FFFF or 0xD800 <= code_point <= 0xDFFF:
        return reference
    return chr(code_point)


def collapse_whitespace(raw):
    return _JS_SPACE_RUN.sub(" ", raw).strip(_JS_SPACE)


def normalize_text(raw):
    return collapse_whitespace(decode_html_entities(raw))


# --- Link text (link-text.js) ---------------------------------------------------------------
class _LinkSpan:
    __slots__ = ("close", "offsets", "start", "text")

    def __init__(self, close, offsets, start, text):
        self.close = close
        self.offsets = offsets
        self.start = start
        self.text = text

    def includes(self, search, from_):
        index = from_ - self.start
        at = self.offsets[index] if 0 <= index < len(self.offsets) else 0
        if at < len(self.text) and self.text[at] == " ":
            at += 1
        return self.text.find(search, at) >= 0


def _read_span(whole, start, close):
    offsets = [0] * (close - start + 1)
    parts = []
    length = 0
    spaced = False
    pos = start
    while pos < close:
        run = pos
        opening = whole.find("<", pos)
        end = whole.find(">", opening + 1) if 0 <= opening < close else -1
        tagged = 0 <= end < close
        text_end = opening if tagged else close
        for i in range(pos, text_end):
            if whole[i] in _JS_SPACE_SET:
                if not spaced:
                    if run < i:
                        parts.append(whole[run:i])
                    parts.append(" ")
                    length += 1
                    spaced = True
                offsets[i - start] = length - 1
                run = i + 1
            else:
                offsets[i - start] = length
                length += 1
                spaced = False
        if run < text_end:
            parts.append(whole[run:text_end])
        if not tagged:
            break
        for i in range(opening - start, end - start + 1):
            offsets[i] = length
        pos = end + 1
    offsets[close - start] = length
    text = "".join(parts)
    return _LinkSpan(close, offsets, start, text[:-1] if spaced else text)


def _link_text_reader(whole, closers):
    """Per-name span cache. shortcut: no suffix automaton, so a page of openers sharing one closer
    is quadratic in the number of openers — upgrade only if a measured page shows it."""
    spans = {}

    def read(from_, name):
        span = spans.get(name)
        if span is None or from_ > span.close:
            closer = closers.get(name)
            if closer is None:
                return None
            match = closer.search(whole, from_)
            if match is None:
                return None
            span = _read_span(whole, from_, match.start())
            spans[name] = span
        return lambda search: span.includes(search, from_)

    return read


def _link_address_survives(open_tag, contains):
    match = _HREF_ATTRIBUTE.search(open_tag)
    href = ""
    if match is not None:
        for group in match.groups():
            if group is not None:
                href = group
                break
    href = href.strip()
    if href == "" or href.startswith("#"):
        return True
    if contains(href):
        return True
    target = _URI_SCHEME.sub("", href, count=1)
    return target != "" and target != href and contains(target)


# --- MathML (mathml.js) ---------------------------------------------------------------------
_MATH_TAG = re.compile(r"<([^<>]*)>")
_MATH_TAG_NAME = re.compile(r"^(\/?)\s*(?:[A-Za-z][\w.-]*:)?([A-Za-z][\w.-]*)")
_MATH_ATTRIBUTE = re.compile(r"""\s*([^\s=/]+)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"']+))""")
_TEX_ENCODING = re.compile(r"(?:^|[^a-z])(?:la)?tex(?:[^a-z]|$)", re.I)
_FLOAT_PREFIX = re.compile(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")

MATH_ROWS = frozenset({"#region", "mrow", "mstyle", "mpadded", "mtd"})
MATH_ACCENTS = frozenset("¯‾^ˆ˙~˜∼→⃗̂̃̇̄←↔ˇ´`¨")
MATH_FENCES = {
    "(": ")", "[": "]", "{": "}", "⟨": "⟩", "〈": "〉",
    "⌊": "⌋", "⌈": "⌉", "|": "|", "‖": "‖",
}
FENCE_CHARACTERS = frozenset(MATH_FENCES) | frozenset(MATH_FENCES.values())
DOUBLE_STRUCK_EXCEPTIONS = {
    "C": "ℂ", "H": "ℍ", "N": "ℕ", "P": "ℙ", "Q": "ℚ", "R": "ℝ", "Z": "ℤ",
}
_XML_WHITESPACE = " \t\r\n"


def _trim_xml_whitespace(text, side="both"):
    start, end = 0, len(text)
    if side in ("both", "start"):
        while start < end and text[start] in _XML_WHITESPACE:
            start += 1
    if side in ("both", "end"):
        while end > start and text[end - 1] in _XML_WHITESPACE:
            end -= 1
    return text[start:end]


def _one_character(text):
    if len(text) == 1:
        return True
    return len(text) == 2 and 0xD800 <= ord(text[0]) <= 0xDBFF


def _double_struck(text):
    out = []
    for char in text:
        if char in DOUBLE_STRUCK_EXCEPTIONS:
            out.append(DOUBLE_STRUCK_EXCEPTIONS[char])
        elif "A" <= char <= "Z":
            out.append(chr(0x1D538 + ord(char) - 0x41))
        elif "a" <= char <= "z":
            out.append(chr(0x1D552 + ord(char) - 0x61))
        elif "0" <= char <= "9":
            out.append(chr(0x1D7D8 + ord(char) - 0x30))
        else:
            out.append(char)
    return "".join(out)


def _math_element(name, attributes, start):
    return {
        "name": name, "attributes": attributes, "children": [], "start": start,
        "end": start, "text": "", "atom": False, "fence": None,
    }


def _math_parse(inner):
    root = _math_element("#region", "", 0)
    order = []
    open_stack = [root]
    open_count = {}
    last = 0
    for match in _MATH_TAG.finditer(inner):
        parent = open_stack[-1]
        if match.start() > last:
            parent["children"].append(inner[last:match.start()])
        last = match.end()
        body = match.group(1)
        tag = _MATH_TAG_NAME.match(body)
        if tag is None:
            continue
        name = tag.group(2).lower()
        if tag.group(1):
            if not open_count.get(name):
                continue
            while True:
                closed = open_stack.pop()
                closed["end"] = match.start()
                open_count[closed["name"]] = open_count.get(closed["name"], 1) - 1
                if closed["name"] == name:
                    break
        else:
            child = _math_element(name, body[tag.end():], last)
            parent["children"].append(child)
            order.append(child)
            if body.rstrip().endswith("/"):
                child["end"] = last
            else:
                open_stack.append(child)
                open_count[name] = open_count.get(name, 0) + 1
    if last < len(inner):
        open_stack[-1]["children"].append(inner[last:])
    for unclosed in open_stack:
        unclosed["end"] = len(inner)
    return root, order


def _math_attribute(node, name):
    text = node["attributes"]
    pos = 0
    while True:
        match = _MATH_ATTRIBUTE.match(text, pos)
        if match is None:
            return None
        key = match.group(1).lower()
        if key == name or key.endswith(":" + name):
            for group in match.group(2, 3, 4):
                if group is not None:
                    return group
        pos = match.end()


def _math_tex_annotation(inner, order):
    for node in order:
        if node["name"] != "annotation":
            continue
        if not _TEX_ENCODING.search(_math_attribute(node, "encoding") or ""):
            continue
        text = _trim_xml_whitespace(inner[node["start"]:node["end"]])
        if text != "":
            return text
    return None


def _math_token(node):
    doubled = _math_attribute(node, "mathvariant") == "double-struck"
    children = node["children"]
    last_index = len(children) - 1
    text = ""
    for index, child in enumerate(children):
        if not isinstance(child, str):
            text += child["text"]
            continue
        piece = child
        if index == 0:
            piece = _trim_xml_whitespace(piece, "start")
        if index == last_index:
            piece = _trim_xml_whitespace(piece, "end")
        text += _double_struck(piece) if doubled else piece
    return text


def _math_joined(items, separator):
    out = []
    for item in items:
        if isinstance(item, str):
            trimmed = _trim_xml_whitespace(item)
            if trimmed == "":
                continue
            out.append(trimmed)
        else:
            out.append(item["text"])
    return separator.join(out) if out else ""


def _math_enclosed(items):
    if len(items) < 2:
        return False
    head, tail = items[0], items[-1]
    if isinstance(head, str) or isinstance(tail, str):
        return False
    opening = head["fence"] or ""
    closing = MATH_FENCES.get(opening)
    if closing is None or tail["fence"] != closing:
        return False
    depth = 1
    for item in items[1:-1]:
        if isinstance(item, str):
            continue
        if item["fence"] == closing:
            depth -= 1
        elif item["fence"] == opening:
            depth += 1
        if depth <= 0:
            return False
    return True


def _math_shape_row(node):
    items = [c for c in node["children"] if not isinstance(c, str) or _trim_xml_whitespace(c) != ""]
    if len(items) == 1 and not isinstance(items[0], str):
        node["atom"] = items[0]["atom"]
        node["fence"] = items[0]["fence"]
        return
    node["atom"] = node["text"] == "" or _one_character(node["text"]) or _math_enclosed(items)


def _math_operand(node):
    if not node:
        return ""
    return node["text"] if (node["atom"] or node["text"] == "") else f"({node['text']})"


def _math_script(mark, node):
    if not node or node["text"] == "":
        return ""
    return mark + node["text"] if _one_character(node["text"]) else f"{mark}{{{node['text']}}}"


def _math_decoration(mark, node):
    if node and _one_character(node["text"]) and node["text"] in MATH_ACCENTS:
        return node["text"]
    return _math_script(mark, node)


def _math_multiscripts(kids):
    if not kids:
        return ""
    base, scripts = kids[0], kids[1:]
    split = next((i for i, n in enumerate(scripts) if n["name"] == "mprescripts"), -1)
    post = scripts if split < 0 else scripts[:split]
    pre = [] if split < 0 else scripts[split + 1:]

    def pairs(side):
        text = ""
        for i in range(0, len(side) - 1, 2):
            sub, sup = side[i], side[i + 1]
            if sub is None or sub["name"] != "none":
                text += _math_script("_", sub)
            if sup is None or sup["name"] != "none":
                text += _math_script("^", sup)
        return text

    return pairs(pre) + _math_operand(base) + pairs(post)


def _math_fenced(node, kids):
    opening = _math_attribute(node, "open")
    opening = "(" if opening is None else opening
    closing = _math_attribute(node, "close")
    closing = ")" if closing is None else closing
    raw_separators = _math_attribute(node, "separators")
    separators = [c for c in ("," if raw_separators is None else raw_separators) if c not in " \t\r\n"]
    text = opening
    for index, kid in enumerate(kids):
        if index > 0:
            text += separators[min(index - 1, len(separators) - 1)] if separators else ""
        text += kid["text"]
    node["text"] = text + closing
    node["atom"] = opening != "" and closing != ""


def _math_finish(node):
    kids = [c for c in node["children"] if not isinstance(c, str)]
    first = kids[0] if kids else None
    second = kids[1] if len(kids) > 1 else None
    third = kids[2] if len(kids) > 2 else None
    name = node["name"]

    if name in ("mi", "mn", "mo", "mtext", "ms"):
        node["text"] = _math_token(node)
        node["atom"] = True
        if name == "mo" and len(node["text"]) <= 2 and node["text"] in FENCE_CHARACTERS:
            node["fence"] = node["text"]
        return
    if name == "mspace":
        node["text"] = " "
        node["atom"] = True
        return
    if name in ("annotation", "annotation-xml"):
        node["text"] = ""
        node["atom"] = True
        return
    if name in ("semantics", "maction"):
        node["text"] = first["text"] if first else ""
        node["atom"] = first["atom"] if first else True
        node["fence"] = first["fence"] if first else None
        return
    if name == "msub":
        node["text"] = _math_operand(first) + _math_script("_", second)
        return
    if name == "msup":
        node["text"] = _math_operand(first) + _math_script("^", second)
        return
    if name == "msubsup":
        node["text"] = _math_operand(first) + _math_script("_", second) + _math_script("^", third)
        return
    if name == "munder":
        node["text"] = _math_operand(first) + _math_decoration("_", second)
        return
    if name == "mover":
        node["text"] = _math_operand(first) + _math_decoration("^", second)
        return
    if name == "munderover":
        node["text"] = (_math_operand(first) + _math_decoration("_", second)
                        + _math_decoration("^", third))
        return
    if name == "mmultiscripts":
        node["text"] = _math_multiscripts(kids)
        return
    if name == "msqrt":
        node["text"] = f"√({_math_joined(node['children'], '')})"
        return
    if name == "mroot":
        node["text"] = f"√[{second['text'] if second else ''}]({first['text'] if first else ''})"
        return
    if name == "mfrac":
        thickness = _math_attribute(node, "linethickness") or ""
        prefix = _FLOAT_PREFIX.match(thickness.lstrip())
        if prefix is None or float(prefix.group(0)) != 0:
            node["text"] = f"{_math_operand(first)}/{_math_operand(second)}"
            return
        # A zero-thickness fraction is a binomial coefficient: fall through to the generic reading.
    if name == "mfenced":
        _math_fenced(node, kids)
        return
    if name == "mtable":
        node["text"] = _math_joined(kids, "; ")
        return
    if name == "mtr":
        node["text"] = _math_joined(kids, " ")
        return
    if name in MATH_ROWS:
        node["text"] = _math_joined(node["children"], "")
        _math_shape_row(node)
        return
    node["text"] = f"{name}({_math_joined(node['children'], ', ')})"


def mathml_text(inner):
    root, order = _math_parse(inner)
    tex = _math_tex_annotation(inner, order)
    if tex is not None:
        return tex
    for node in reversed(order):
        _math_finish(node)
    _math_finish(root)
    return root["text"]


# --- Markup stripping (crossref-service.js) -------------------------------------------------
def _replace_regions(text, region, read):
    opener, closer = region
    out = []
    resume = 0
    pos = 0
    while True:
        opening = opener.search(text, pos)
        if opening is None:
            break
        closing = closer.search(text, opening.end())
        if closing is None:
            break
        out.append(text[resume:opening.start()])
        out.append(read(text[opening.end():closing.start()]))
        resume = closing.end()
        pos = resume
    out.append(text[resume:])
    return "".join(out)


def _top_level_elements(inner):
    depth = 0
    start = -1
    for match in TAG.finditer(inner):
        tag, close, self_close = match.group(0), match.group(1), match.group(3)
        if close:
            if depth == 0:
                continue
            depth -= 1
            if depth == 0 and start >= 0:
                yield inner[start:match.end()]
                start = -1
            continue
        if self_close:
            if depth == 0:
                yield tag
            continue
        if depth == 0:
            start = match.start()
        depth += 1


def _first_alternative(inner):
    saw_child = False
    for child in _top_level_elements(inner):
        saw_child = True
        if _NOT_JS_SPACE.search(re.sub(r"<[^>]*>", "", child)):
            return child
    return "" if saw_child else inner


def _separate_words(run, offset, whole):
    before = whole[offset - 1] if offset > 0 else None
    after_index = offset + len(run)
    after = whole[after_index] if after_index < len(whole) else None
    if not before or not after or not _WORD_CHAR.match(after):
        return ""
    if _WORD_CHAR.match(before):
        return ""
    return " " if _SENTENCE_END.match(before) else ""


def _last_index(values, value):
    for index in range(len(values) - 1, -1, -1):
        if values[index] == value:
            return index
    return -1


def read_numeric_superscripts(text):
    """A numeric JATS superscript keeps caret notation (10^{16}, GeV^2) instead of losing its digits."""
    if "<" not in text:
        return text
    plain_chars = []
    completed = []
    stack = []
    length = 0
    invalid = 0
    previous = 0

    def attach(frame, target_list):
        target_list.extend(frame["children"])

    for match in TAG.finditer(text):
        tag = match.group(0)
        offset = match.start()
        close, name, self_close = match.group(1), match.group(2).lower(), match.group(3)
        plain = decode_html_entities(text[previous:offset])
        plain_chars.extend(plain)
        length = len(plain_chars)
        if _NON_NUMERIC.search(plain):
            invalid += 1
        if name in ("sup", "superscript"):
            if close:
                opener = stack.pop() if stack and stack[-1]["name"] == name else None
                enclosing = stack[-1]["children"] if stack else completed
                if opener is not None and opener["invalid"] == invalid and length > opener["content"]:
                    pieces = []
                    cursor = opener["content"]
                    for inner in opener["children"]:
                        pieces.append("".join(plain_chars[cursor:inner["from"]]))
                        pieces.append(inner["value"])
                        cursor = inner["to"]
                    pieces.append("".join(plain_chars[cursor:length]))
                    value = "".join(pieces)
                    start = opener["start"]
                    while start > 0 and text[start - 1] in _JS_SPACE_SET:
                        start -= 1
                    enclosing.append({
                        "start": start,
                        "end": offset + len(tag),
                        "from": opener["content"],
                        "to": length,
                        "value": f"^{value}" if len(value) == 1 else f"^{{{value}}}",
                    })
                    # The converted superscript is valid content for an enclosing superscript.
                    invalid -= 1
                elif opener is not None:
                    attach(opener, enclosing)
            elif not self_close:
                stack.append({"name": name, "start": offset, "content": length,
                              "invalid": invalid + 1, "children": []})
                invalid += 1
        elif name not in INLINE_ELEMENTS:
            invalid += 1
        previous = offset + len(tag)
    while stack:
        attach(stack.pop(), stack[-1]["children"] if stack else completed)
    if not completed:
        return text
    completed.sort(key=lambda edit: edit["start"])
    out = []
    cursor = 0
    for edit in completed:
        out.append(text[cursor:edit["start"]])
        out.append(edit["value"])
        cursor = edit["end"]
    out.append(text[cursor:])
    return "".join(out)


def strip_tags(text, unlisted):
    text = read_numeric_superscripts(text)
    removed = []
    unclosed = set()
    reader = _link_text_reader(text, _LINK_CLOSERS)

    def replace(match):
        tag, close, self_close = match.group(0), match.group(1), match.group(3)
        offset = match.start()
        name = match.group(2).lower()
        verdict = ELEMENT_VERDICTS.get(name, unlisted)
        if verdict == "keep":
            if close:
                if name not in removed:
                    return tag
            elif self_close or name in unclosed:
                return tag
            else:
                contains = reader(offset + len(tag), name)
                if contains is None:
                    unclosed.add(name)
                    return tag
                if not _link_address_survives(tag, contains):
                    return tag
                verdict = "inline"
        if close:
            opener = _last_index(removed, name)
            if opener >= 0:
                removed.pop(opener)
        elif not self_close:
            removed.append(name)
        if verdict == "tight":
            return ""
        if verdict == "block":
            return " "
        return _separate_words(tag, offset, text)

    return TAG.sub(replace, text)


def strip_markup(raw, unlisted):
    selected = _replace_regions(raw, ALTERNATIVES, lambda inner: " " + _first_alternative(inner) + " ")
    read = _replace_regions(selected, MATHML, lambda inner: f" {mathml_text(inner)} ")
    cited = _replace_regions(read, CITATION, lambda inner: strip_tags(inner, "inline"))
    return collapse_whitespace(strip_tags(cited, unlisted))


def normalize_markup_text(raw):
    return normalize_text(strip_markup(raw, "block"))


def normalize_reference_text(raw):
    return normalize_text(strip_markup(raw, "keep"))


# --- Dates, DOIs, ISSNs ---------------------------------------------------------------------
WORK_DATE_SOURCES = ("published", "published-print", "published-online", "issued")
WORK_SUMMARY_DATE_SOURCES = ("published", "published-print", "published-online")


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def parse_date_parts(raw):
    """Stops at the first component Crossref records as unknown, and drops every component below it."""
    if not isinstance(raw, dict):
        return None
    date_parts = raw.get("date-parts")
    if not isinstance(date_parts, list) or not date_parts or not isinstance(date_parts[0], list):
        return None
    first = date_parts[0]
    if not first or not _is_number(first[0]):
        return None
    parsed = {"year": first[0]}
    if len(first) > 1 and _is_number(first[1]):
        parsed["month"] = first[1]
        if len(first) > 2 and _is_number(first[2]):
            parsed["day"] = first[2]
    return parsed


def resolve_date(raw, sources):
    for source in sources:
        parsed = parse_date_parts((raw or {}).get(source))
        if parsed is not None:
            return parsed
    return None


def resolve_work_date(raw):
    return resolve_date(raw, WORK_DATE_SOURCES)


def resolve_work_summary_date(raw):
    return resolve_date(raw, WORK_SUMMARY_DATE_SOURCES)


_DOI_RESOLVER = re.compile(r"^https?://(?:dx\.)?doi\.org/", re.I)
_DOI_SCHEME = re.compile(r"^doi:", re.I)


def normalize_doi(raw):
    return _DOI_SCHEME.sub("", _DOI_RESOLVER.sub("", raw), count=1)


_NOT_ISSN_CHARACTER = re.compile(r"[^0-9X]", re.I)
_ISSN_RUN = re.compile(r"\d{7}[\dX]", re.I)


def assert_issn_filters(filter_str):
    """Pre-validate the issn filter: a malformed ISSN makes Crossref answer 500, which would
    otherwise be read as an outage rather than as the caller's typo."""
    for pair in filter_str.split(","):
        if not pair.startswith("issn:"):
            continue
        value = pair[5:]
        if _ISSN_RUN.search(_NOT_ISSN_CHARACTER.sub("", value)):
            continue
        subject = ('filter "issn" was sent blank' if value.strip() == ""
                   else f'filter "issn" value "{value}"')
        raise CrossrefError(
            f"{subject} is not an ISSN — the issn filter takes NNNN-NNNX: four digits, three "
            "digits, then a check digit or X, the hyphen optional.",
            reason=INVALID_PARAMETER,
            data={"rejected": [{"type": "issn-not-valid", "value": value}]},
            hint='Pass the issn filter one ISSN in NNNN-NNNX form, for example {"issn":"0028-0836"}; '
                 "crossref_search_journals lists the ISSNs a journal is registered under.",
        )


def readable_issns(values):
    seen = []
    for value in values or []:
        match = _ISSN_RUN.search(_NOT_ISSN_CHARACTER.sub("", value or ""))
        if match is None:
            continue
        run = match.group(0).upper()
        issn = f"{run[:4]}-{run[4:]}"
        if issn not in seen:
            seen.append(issn)
    return seen


# --- Blank input, page sizes, cursors -------------------------------------------------------
def non_blank(value):
    return value if (value is not None and value.strip(_JS_SPACE)) else None


def is_blank(value):
    return value is not None and value.strip(_JS_SPACE) == ""


def clamp_page_size(name, requested, cap):
    if requested <= cap:
        return {"value": requested, "notice": None}
    return {
        "value": cap,
        "notice": f"{name} {requested} is above the per-call cap of {cap}, so {cap} was applied.",
    }


def fit_window(offset_name, offset, ceiling, limit, requested, capped):
    rows = min(capped["value"], ceiling - offset)
    if rows == capped["value"]:
        return {"rows": rows, "cut": None}
    over = (f"rows {requested} is above the per-call cap of {capped['value']}, and "
            f"{offset_name} {offset} + {capped['value']}"
            if capped["notice"] else f"{offset_name} {offset} + rows {requested}")
    return {"rows": rows, "cut": f"{over} would pass the {limit}, so {rows} was applied"}


def next_page_offset(offset, returned, total, cap):
    following = offset + returned
    if following >= total:
        return {"kind": "end"}
    if following >= cap:
        return {"kind": "ceiling"}
    return {"kind": "next", "offset": following}


_BAD_PERCENT = re.compile(r"%(?![0-9A-Fa-f]{2})")


def cursor_notice(cursor):
    """A warning only — an opaque token always reaches Crossref through the request path."""
    if cursor is None or cursor == "*":
        return None
    try:
        cleaned = re.sub(r"[ \t\n\f\r]", "", cursor)
        if len(cleaned) % 4 == 1:
            return _CURSOR_RESTART_NOTICE
        if len(cleaned) % 4:
            cleaned += "=" * (4 - len(cleaned) % 4)
        decoded = base64.b64decode(cleaned, validate=True).decode("latin-1")
        comma = decoded.find(",")
        if comma > 0 and decoded[:comma].strip():
            tail = decoded[comma + 1:]
            if _BAD_PERCENT.search(tail):
                return _CURSOR_RESTART_NOTICE
            if re.match(r"^10\.\d{4,9}/\S+$", urllib.parse.unquote(tail), re.I):
                return None
    except (ValueError, binascii.Error):
        return _CURSOR_RESTART_NOTICE
    return _CURSOR_RESTART_NOTICE


# --- Transport ------------------------------------------------------------------------------
_REJECTED_KEY = re.compile(r'"(type|value|message)"\s*:\s*"((?:[^"\\]|\\.)*)"')


def _json_unescape(raw):
    try:
        return json.loads('"' + raw + '"')
    except ValueError:
        return raw


def _read_rejected(detail):
    """Tolerant prefix extraction: the 400 body is truncated upstream of here, so a closed object
    is not required — the first entry's type and value survive even when its message does not."""
    entries = []
    current = None
    for match in _REJECTED_KEY.finditer(detail):
        key, raw = match.group(1), match.group(2)
        if key == "type":
            if current is not None:
                entries.append(current)
            current = {"type": _json_unescape(raw), "value": "", "message": ""}
        elif current is not None:
            current[key] = _json_unescape(raw)
    if current is not None:
        entries.append(current)
    return entries


def _describe_rejected(entry):
    if entry["type"] == "filter-not-available":
        return f'filter key "{entry["value"]}" is not a Crossref filter'
    message = collapse_whitespace(entry["message"])
    return f'"{entry["value"]}"' + (f" — {message}" if message else "")


def _crossref_rejection(rejected):
    if not rejected:
        return CrossrefError(
            "Crossref rejected the request with HTTP 400 and no reason it could parse. Check that "
            "filter keys are hyphenated and that each filter value has the form its key takes.",
            reason=INVALID_PARAMETER,
            data={"rejected": []},
        )
    reason = _REJECTION_REASONS.get(rejected[0]["type"], INVALID_PARAMETER)
    described = "; ".join(_describe_rejected(entry) for entry in rejected)
    return CrossrefError(
        f"Crossref rejected the request: {described}",
        reason=reason,
        data={"rejected": [{"type": e["type"], "value": e["value"]} for e in rejected]},
    )


def _detail_of(exc):
    prefix = f"HTTP {exc.status}: "
    message = str(exc)
    return message[len(prefix):] if message.startswith(prefix) else message


def _request(path, single=False):
    try:
        body = fetch(BASE_URL + path)
    except HttpError as exc:
        if exc.status == 400:
            raise _crossref_rejection(_read_rejected(_detail_of(exc))) from None
        if exc.status == 404:
            rejected = _read_rejected(_detail_of(exc))
            if any(entry["type"] == "cursor-invalid" for entry in rejected):
                raise _crossref_rejection(rejected) from None
            if single:
                raise _NotFound() from None
        raise
    text = body.decode("utf-8", errors="replace")
    if _HTML_LEAD.match(text):
        raise CrossrefError(
            "Crossref returned HTML instead of JSON — likely rate-limited or under maintenance.",
            reason=UPSTREAM_UNAVAILABLE,
        )
    if not _NOT_JS_SPACE.search(text):
        raise CrossrefError("Crossref returned HTTP 200 with an empty body.",
                            reason=UPSTREAM_UNAVAILABLE)
    try:
        envelope = json.loads(text)
    except ValueError:
        raise CrossrefError("Crossref returned HTTP 200 with a body that is not valid JSON.",
                            reason=MALFORMED_RESPONSE) from None
    if not isinstance(envelope, dict) or "message" not in envelope:
        raise CrossrefError("Crossref returned HTTP 200 without a message envelope.",
                            reason=MALFORMED_RESPONSE)
    message = envelope["message"]
    if single:
        if not isinstance(message, dict) or not message:
            raise CrossrefError("Crossref returned HTTP 200 with an empty or malformed record.",
                                reason=MALFORMED_RESPONSE)
        return message
    if (not isinstance(message, dict) or not isinstance(message.get("items"), list)
            or not isinstance(message.get("total-results"), int)
            or isinstance(message.get("total-results"), bool)):
        raise CrossrefError("Crossref returned HTTP 200 with a malformed result page.",
                            reason=MALFORMED_RESPONSE)
    return message


def _quote(value):
    # encodeURIComponent's unreserved set, so a DOI suffix keeps the characters Crossref deposits.
    return urllib.parse.quote(str(value), safe="!~*'()")


def _to_works_search_result(message):
    result = {
        "totalResults": message.get("total-results"),
        "itemsPerPage": message.get("items-per-page"),
        "items": _dicts(message.get("items")),
    }
    if message.get("next-cursor") is not None:
        result["nextCursor"] = message["next-cursor"]
    return result


def _works_list_page_params(rows, offset=0, cursor=None):
    params = [("rows", str(rows))]
    if cursor is not None:
        params.append(("cursor", cursor))
        params.append(("sort", "created"))
    else:
        if offset > 0:
            params.append(("offset", str(offset)))
        params.append(("sort", "published"))
    params.append(("order", "desc"))
    params.append(("select", WORKS_LIST_SELECT))
    return params


def _search_works_service(opts):
    params = []
    for key, name in (("query", "query"), ("query_bibliographic", "query.bibliographic"),
                      ("query_title", "query.title"), ("query_author", "query.author"),
                      ("query_container_title", "query.container-title")):
        if opts.get(key) is not None:
            params.append((name, opts[key]))
    params.append(("rows", str(opts["rows"])))
    if opts.get("cursor") is not None:
        params.append(("cursor", opts["cursor"]))
    elif (opts.get("offset") or 0) > 0:
        params.append(("offset", str(opts["offset"])))
    if opts.get("sort") is not None:
        params.append(("sort", opts["sort"]))
    if opts.get("order") is not None:
        params.append(("order", opts["order"]))
    if opts.get("filter"):
        filter_str = ",".join(f"{key}:{value}" for key, value in opts["filter"].items())
        assert_issn_filters(filter_str)
        params.append(("filter", filter_str))
    fields = opts["fields"]
    params.append(("select", ",".join(fields if "DOI" in fields else ["DOI", *fields])))
    message = _request("/works?" + urllib.parse.urlencode(params))
    return _to_works_search_result(message)


def _search_journals_service(rows, offset, query, issn):
    if issn is not None:
        message = _request("/journals/" + _quote(issn), single=True)
        return {"totalResults": 1, "items": [message]}
    params = []
    if query is not None:
        params.append(("query", query))
    params.append(("rows", str(rows)))
    if offset > 0:
        params.append(("offset", str(offset)))
    message = _request("/journals?" + urllib.parse.urlencode(params))
    return {"totalResults": message.get("total-results"), "items": _dicts(message.get("items"))}


def _search_funders_service(rows, offset, query, funder_doi):
    if funder_doi is not None:
        message = _request("/funders/" + _quote(normalize_doi(funder_doi)), single=True)
        return {"totalResults": 1, "items": [message]}
    params = []
    if query is not None:
        params.append(("query", query))
    params.append(("rows", str(rows)))
    if offset > 0:
        params.append(("offset", str(offset)))
    message = _request("/funders?" + urllib.parse.urlencode(params))
    return {"totalResults": message.get("total-results"), "items": _dicts(message.get("items"))}


def _get_journal_works(issns, rows, offset, cursor):
    params = _works_list_page_params(rows, offset, cursor)
    params.append(("filter", ",".join(f"issn:{issn}" for issn in issns)))
    return _to_works_search_result(_request("/works?" + urllib.parse.urlencode(params)))


def _get_funder_works(funder_id, rows, offset, cursor):
    params = _works_list_page_params(rows, offset, cursor)
    path = "/funders/" + _quote(normalize_doi(funder_id)) + "/works?" + urllib.parse.urlencode(params)
    return _to_works_search_result(_request(path))


def _get_single(path):
    try:
        return _request(path, single=True)
    except _NotFound:
        return None


# --- Record projections ---------------------------------------------------------------------
def _dicts(values):
    return [value for value in values if isinstance(value, dict)] if isinstance(values, list) else []


def _strings(values):
    return [value for value in values if isinstance(value, str)] if isinstance(values, list) else []


def _ror_id(ids):
    for entry in _dicts(ids):
        if (entry.get("id-type") or "").upper() == "ROR":
            return entry.get("id")
    return None


def _normalize_affiliation(affiliation):
    out = {}
    if affiliation.get("name") is not None:
        out["name"] = normalize_text(affiliation["name"])
    ror = _ror_id(affiliation.get("id"))
    if ror is not None:
        out["ror"] = ror
    return out


def _normalize_author(author):
    out = {}
    for key, name in (("given", "given"), ("family", "family"), ("name", "name")):
        if author.get(key):
            out[name] = normalize_text(author[key])
    if author.get("ORCID"):
        out["orcid"] = author["ORCID"]
    affiliations = _dicts(author.get("affiliation"))
    if affiliations:
        out["affiliation"] = [_normalize_affiliation(a) for a in affiliations]
    if author.get("sequence"):
        out["sequence"] = author["sequence"]
    return out


def _normalize_funder(funder):
    out = {}
    if funder.get("name") is not None:
        out["name"] = normalize_text(funder["name"])
    if funder.get("DOI"):
        out["doi"] = funder["DOI"]
    ror = _ror_id(funder.get("id"))
    if ror is not None:
        out["ror"] = ror
    if funder.get("award"):
        out["award"] = funder["award"]
    return out


def _group_relations(relation):
    if not isinstance(relation, dict):
        return []
    groups = []
    for rel_type, entries in relation.items():
        by_scheme = {}
        for entry in _dicts(entries):
            key = f"{entry.get('id-type')} {entry.get('asserted-by')}"
            group = by_scheme.get(key)
            if group is None:
                group = {"type": rel_type, "idType": entry.get("id-type"),
                         "assertedBy": entry.get("asserted-by"), "ids": []}
                by_scheme[key] = group
                groups.append(group)
            group["ids"].append(entry.get("id"))
    return groups


def _normalize_update(update):
    out = {}
    for key, name in (("DOI", "doi"), ("type", "type"), ("source", "source")):
        if update.get(key) is not None:
            out[name] = update[key]
    if update.get("record-id") is not None:
        out["recordId"] = update["record-id"]
    updated = parse_date_parts(update.get("updated"))
    if updated is not None:
        out["updated"] = updated
    return out


def _project_updates(raw):
    out = {}
    updated_by = _dicts(raw.get("updated-by"))
    if updated_by:
        out["updatedBy"] = [_normalize_update(u) for u in updated_by]
    update_to = _dicts(raw.get("update-to"))
    if update_to:
        out["updateTo"] = [_normalize_update(u) for u in update_to]
    return out


def _update_notice(updates, doi):
    sources_by_type = {}
    for update in updates:
        sources = sources_by_type.setdefault(update.get("type", ""), [])
        source = update.get("source", "")
        if source not in sources:
            sources.append(source)
    listed = "; ".join(f"{type_} ({', '.join(sources)})" for type_, sources in sources_by_type.items())
    own = (doi or "").lower()
    in_place = sum(1 for u in updates if (u.get("doi") or "").lower() == own)
    if in_place == len(updates):
        where = ("Every entry names this work's own DOI: the update was made to this record in "
                 "place, so there is no separate notice to fetch.")
    elif in_place > 0:
        where = ("updatedBy names each notice DOI; call crossref_get_work with one other than this "
                 "work's own to read it — an entry naming this work's DOI records an update made to "
                 "this record in place.")
    else:
        where = "updatedBy names each notice DOI; call crossref_get_work with one to read it."
    return f"Crossref records updates to this work: {listed}. {where}"


def _project_locators(raw):
    out = {}
    for key in ("volume", "issue", "page", "article-number"):
        if raw.get(key) is not None:
            out["articleNumber" if key == "article-number" else key] = raw[key]
    return out


def _normalize_coverage(coverage):
    groups = {}
    if isinstance(coverage, dict):
        for key, value in coverage.items():
            if key.endswith("-current"):
                category, window = key[: -len("-current")], "current"
            elif key.endswith("-backfile"):
                category, window = key[: -len("-backfile")], "backfile"
            else:
                continue
            groups.setdefault(category, {"category": category})[window] = value
    return sorted(groups.values(), key=lambda entry: entry["category"])


def _member_id(raw):
    member = raw.get("member")
    return int(member) if member is not None and re.fullmatch(r"\d+", str(member)) else None


def _validate_int(name, value, minimum, maximum):
    if not isinstance(value, int) or isinstance(value, bool) or not minimum <= value <= maximum:
        raise CrossrefError(f"{name} must be an integer between {minimum} and {maximum}.",
                            reason=INVALID_PARAMETER)


_DOI_PATTERN = re.compile(r"^(?:https?://(?:dx\.)?doi\.org/|doi:)?10\.\d{4,9}/\S+$", re.I)
_DOI_MESSAGE = ('DOI must be "10." followed by 4–9 digits and a slash, e.g. '
                '"10.1038/nature12373", optionally wrapped in its resolver '
                '("https://doi.org/…", "doi:…").')
_ISSN_PATTERN = re.compile(r"^\d{4}-?\d{3}[\dX]$", re.I)
_FUNDER_DOI_PATTERN = re.compile(r"^(?:(?:https?://(?:dx\.)?doi\.org/|doi:)?10\.13039/)?\d+$", re.I)
_PREFIX_PATTERN = re.compile(r"^10\.\d+$")


def _require_doi(doi):
    if not _DOI_PATTERN.match(doi or ""):
        raise CrossrefError(_DOI_MESSAGE, reason=INVALID_PARAMETER)
    return normalize_doi(doi)


def _not_found(reason, message, data, hint):
    return CrossrefError(message, reason=reason, data=data, hint=hint)


_DOI_NOT_FOUND_HINT = (
    "Verify the DOI is correct or use crossref_search_works to find similar works by title or "
    "author. A DOI registered with another agency — DataCite, mEDRA, JaLC — has no Crossref record."
)


def _respond(callback):
    begin_call()
    try:
        return json.dumps(callback(), ensure_ascii=False, indent=2)
    except CrossrefError as exc:
        envelope = {"error": scrub_error(exc), "reason": exc.reason}
        envelope.update(exc.data)
        if exc.hint:
            envelope["hint"] = exc.hint
        return json.dumps(envelope, ensure_ascii=False, indent=2)
    except HttpError as exc:
        return json.dumps({"error": str(exc), "status": exc.status, "url": exc.url,
                           "retryable": exc.retryable}, ensure_ascii=False, indent=2)
    except Exception as exc:
        return json.dumps({"error": scrub_error(exc)}, ensure_ascii=False, indent=2)


# --- Tools ----------------------------------------------------------------------------------
@mcp.tool()
def get_work(doi: str, offset: int = 0, limit: int = 25) -> str:
    """Resolve a DOI to its full Crossref metadata record: title, authors, editors, affiliations,
    abstract (when deposited), container with the volume, issue, pages and article number that
    locate the work in it, ISSNs and ISBNs, publication date, type, licenses, full-text links and
    funder acknowledgements. The author list is paged: authorCount is the full deposited total,
    offset and limit select the page (25 by default), and when authors remain the response carries
    nextOffset to pass back as offset — large-collaboration papers deposit thousands. updatedBy
    names each correction, retraction or expression of concern issued against this work;
    updateTo names the works this record is itself a notice for. memberId is the member that holds
    the DOI now; referencesCount is the outgoing reference count, and crossref_get_references
    returns the entries. Incoming citations are not available through Crossref — use OpenAlex."""
    def run():
        bare = _require_doi(doi)
        _validate_int("offset", offset, 0, ENTRY_LIMIT_CEILING)
        _validate_int("limit", limit, 1, ENTRY_LIMIT_CEILING)
        limit_clamp = clamp_page_size("limit", limit, GET_WORK_LIMIT_CAP)
        cap = limit_clamp["value"]
        raw = _get_single("/works/" + _quote(bare))
        if raw is None:
            raise _not_found("doi_not_found", f"No Crossref record for DOI: {bare}",
                             {"doi": bare}, _DOI_NOT_FOUND_HINT)

        titles = _strings(raw.get("title"))
        title = normalize_markup_text(titles[0]) if titles else None
        subtitle = None
        subtitles = _strings(raw.get("subtitle")) or _strings(raw.get("short-title"))
        if subtitles:
            subtitle = normalize_markup_text(subtitles[0])
        container_titles = [normalize_markup_text(t)
                            for t in _strings(raw.get("container-title"))]
        container_title = container_titles[0] if container_titles else None
        published = resolve_work_date(raw)
        raw_authors = raw.get("author")
        deposited_authors = _dicts(raw_authors) if isinstance(raw_authors, list) else None
        author_total = len(deposited_authors) if deposited_authors else 0
        author_page = ([_normalize_author(a) for a in deposited_authors[offset:offset + cap]]
                       if deposited_authors is not None else None)
        author_next = offset + (len(author_page) if author_page is not None else 0)
        updates = _project_updates(raw)
        relations = _group_relations(raw["relation"]) if raw.get("relation") else []

        notices = []
        if updates.get("updatedBy"):
            notices.append(_update_notice(updates["updatedBy"], raw.get("DOI")))
        if limit_clamp["notice"]:
            notices.append(limit_clamp["notice"])
        page_cut = author_next < author_total
        if author_total > 0 and offset >= author_total:
            notices.append(f"Offset {offset} is past the end of this author list ({author_total} "
                           f"authors). Request an offset below {author_total}.")
        elif page_cut:
            notices.append(f"Showing authors {offset + 1}–{author_next} of {author_total}. "
                           f"Call again with offset={author_next} for the next page.")

        result = {"doi": raw.get("DOI")}
        if title is not None:
            result["title"] = title
        if subtitle is not None:
            result["subtitle"] = subtitle
        if raw.get("type") is not None:
            result["type"] = raw["type"]
        result.update(updates)
        if relations:
            result["relations"] = relations
        if author_page is not None:
            result["authors"] = author_page
            result["authorCount"] = author_total
            result["offset"] = offset
        editors = _dicts(raw.get("editor"))
        if editors:
            result["editors"] = [_normalize_author(e) for e in editors]
        if raw.get("abstract") is not None:
            result["abstract"] = normalize_markup_text(raw["abstract"])
        if raw.get("is-referenced-by-count") is not None:
            result["isReferencedByCount"] = raw["is-referenced-by-count"]
        if raw.get("references-count") is not None:
            result["referencesCount"] = raw["references-count"]
        if container_title is not None:
            result["containerTitle"] = container_title
            result["containerTitles"] = container_titles
        result.update(_project_locators(raw))
        if raw.get("ISSN"):
            result["issn"] = raw["ISSN"]
        if raw.get("ISBN"):
            result["isbn"] = raw["ISBN"]
        if raw.get("publisher") is not None:
            result["publisher"] = normalize_text(raw["publisher"])
        member_id = _member_id(raw)
        if member_id is not None:
            result["memberId"] = member_id
        if published is not None:
            result["published"] = published
        funders = _dicts(raw.get("funder"))
        if funders:
            result["funders"] = [_normalize_funder(f) for f in funders]
        licenses = _dicts(raw.get("license"))
        if licenses:
            result["licenses"] = [{
                "url": entry.get("URL"),
                **({"contentVersion": entry["content-version"]} if entry.get("content-version") else {}),
                **({"delayInDays": entry["delay-in-days"]}
                   if entry.get("delay-in-days") is not None else {}),
                **({"start": entry["start"]["date-time"]}
                   if (entry.get("start") or {}).get("date-time") is not None else {}),
            } for entry in licenses]
        links = _dicts(raw.get("link"))
        if links:
            result["links"] = [{
                "url": entry.get("URL"),
                **({"contentType": entry["content-type"]} if entry.get("content-type") else {}),
                **({"contentVersion": entry["content-version"]}
                   if entry.get("content-version") is not None else {}),
                **({"intendedApplication": entry["intended-application"]}
                   if entry.get("intended-application") else {}),
            } for entry in links]
        if raw.get("URL"):
            result["url"] = raw["URL"]
        subjects = _strings(raw.get("subject"))
        if subjects:
            result["subject"] = [normalize_text(s) for s in subjects]
        if raw.get("language"):
            result["language"] = raw["language"]
        if page_cut:
            result["nextOffset"] = author_next
            result["truncated"] = True
            result["shown"] = len(author_page or [])
            result["cap"] = cap
            result["notice"] = " ".join(notices)
        elif notices:
            result["notice"] = " ".join(notices)
        return result

    return _respond(run)


@mcp.tool()
def get_references(doi: str, offset: int = 0, limit: int = 100) -> str:
    """Return a page of the outgoing reference list for a DOI — the works this paper cites. Each
    reference carries the deposited citation string and, where Crossref resolved it, a DOI to look
    up with crossref_get_work. Results are paged: referenceCount is the full deposited total, and
    when more remain the response carries nextOffset to pass back as offset. Coverage varies by
    publisher; many older works have no indexed references. Incoming citations are not available
    through Crossref — use OpenAlex for those."""
    def run():
        bare = _require_doi(doi)
        _validate_int("offset", offset, 0, ENTRY_LIMIT_CEILING)
        _validate_int("limit", limit, 1, ENTRY_LIMIT_CEILING)
        limit_clamp = clamp_page_size("limit", limit, GET_REFERENCES_LIMIT_CAP)
        cap = limit_clamp["value"]
        notice = limit_clamp["notice"]

        def with_clamp(text):
            return f"{notice} {text}" if notice else text

        raw = _get_single("/works/" + _quote(bare))
        if raw is None:
            raise _not_found("doi_not_found", f"No Crossref record for DOI: {bare}",
                             {"doi": bare}, _DOI_NOT_FOUND_HINT)

        deposited = _dicts(raw.get("reference"))
        if not deposited:
            return {
                "doi": raw.get("DOI"), "referenceCount": 0, "offset": offset, "references": [],
                "notice": with_clamp(
                    "No reference list indexed for this work. Coverage varies by publisher and era; "
                    "pre-2000 works and non-participating publishers often have no indexed "
                    "references. Try OpenAlex for alternative reference data."),
            }
        total = len(deposited)
        if offset >= total:
            return {
                "doi": raw.get("DOI"), "referenceCount": total, "offset": offset, "references": [],
                "notice": with_clamp(f"Offset {offset} is past the end of this reference list "
                                    f"({total} references). Request an offset below {total}."),
            }
        page = deposited[offset:offset + cap]
        next_offset = offset + len(page)
        result = {
            "doi": raw.get("DOI"), "referenceCount": total, "offset": offset,
            "references": [_project_reference(entry) for entry in page],
        }
        if next_offset < total:
            result["nextOffset"] = next_offset
            result["truncated"] = True
            result["shown"] = len(page)
            result["cap"] = cap
            result["notice"] = with_clamp(
                f"Showing references {offset + 1}–{next_offset} of {total}. "
                f"Call again with offset={next_offset} for the next page.")
        elif notice:
            result["notice"] = notice
        return result

    return _respond(run)


_ISSN_URI_PREFIX = re.compile(r"^https?://id\.crossref\.org/issn/", re.I)


def _project_reference(entry):
    out = {}
    if entry.get("key"):
        out["key"] = entry["key"]
    if entry.get("DOI"):
        out["doi"] = entry["DOI"]
    for key, name in (("unstructured", "unstructured"), ("author", "author"),
                      ("journal-title", "journalTitle"), ("article-title", "articleTitle"),
                      ("volume-title", "volumeTitle"), ("series-title", "seriesTitle")):
        if entry.get(key):
            out[name] = normalize_reference_text(entry[key])
    for key, name in (("year", "year"), ("volume", "volume"), ("issue", "issue"),
                      ("first-page", "firstPage"), ("edition", "edition"),
                      ("doi-asserted-by", "doiAssertedBy")):
        if entry.get(key):
            out[name] = entry[key]
    if entry.get("ISSN"):
        issn = _ISSN_URI_PREFIX.sub("", entry["ISSN"].strip())
        if issn:
            out["issn"] = issn
    return out


@mcp.tool()
def search_works(
    query: str | None = None,
    query_bibliographic: str | None = None,
    query_title: str | None = None,
    query_author: str | None = None,
    query_container_title: str | None = None,
    filter: dict[str, str] | None = None,
    fields: list[SelectField] | None = None,
    rows: int = 20,
    author_limit: int = 25,
    offset: int | None = None,
    cursor: str | None = None,
    sort: SortField | None = None,
    order: SortOrder | None = None,
) -> str:
    """Search the Crossref works index (~188M records) by free text and/or structured filters. The
    generic query matches loosely across all fields; scope precisely with query_title,
    query_author and query_container_title, or resolve a known citation to its DOI with
    query_bibliographic. Use filter for structured filtering (hyphen-separated Crossref keys, string
    values). Each work returns at most author_limit authors (25 by default) with authorCount
    reporting the full deposited total; crossref_get_work pages the whole author list. fields
    reduces the payload and its names are case-sensitive; DOI is always returned whether or not it
    is listed. Offset paging is capped at ~10K results; use cursor="*" to start deep paging, then
    pass nextCursor from each response. A walk with a query term and no sort runs by relevance. The
    walk ends on the page where nextCursor is absent. Cursor and offset cannot be combined."""
    def run():
        _validate_int("rows", rows, 1, ROWS_CEILING)
        _validate_int("author_limit", author_limit, 1, ENTRY_LIMIT_CEILING)
        if offset is not None:
            _validate_int("offset", offset, 0, SEARCH_WORKS_OFFSET_CAP)

        cursor_value = cursor.strip() if cursor is not None else None
        cursor_value = cursor_value or None
        terms = {
            "query": non_blank(query),
            "query_bibliographic": non_blank(query_bibliographic),
            "query_title": non_blank(query_title),
            "query_author": non_blank(query_author),
            "query_container_title": non_blank(query_container_title),
        }
        filter_entries = [(key, value) for key, value in (filter or {}).items() if not is_blank(value)]
        filter_value = dict(filter_entries) if filter_entries else None
        sort_value = non_blank(sort)
        relevance_walk = (cursor_value is not None and sort_value is None
                          and any(term is not None for term in terms.values()))
        sort_value = "score" if relevance_walk else sort_value
        order_value = None if relevance_walk else non_blank(order)
        only_blank_terms = (
            filter_value is None
            and all(term is None for term in terms.values())
            and any(is_blank(value) for value in
                    [query, query_bibliographic, query_title, query_author, query_container_title,
                     *(filter or {}).values()])
        )

        if cursor_value is not None and offset is not None:
            raise CrossrefError("Provide cursor or offset, not both.", reason="cursor_offset_conflict")
        if offset is not None and offset >= SEARCH_WORKS_OFFSET_CAP:
            raise CrossrefError(
                f"Offset {offset} is at or past the ~{SEARCH_WORKS_OFFSET_CAP} limit Crossref puts "
                "on offset + rows, so no page starts there.",
                reason="offset_too_large", data={"offset": offset})

        rows_clamp = clamp_page_size("rows", rows, SEARCH_WORKS_ROWS_CAP)
        author_clamp = clamp_page_size("author_limit", author_limit, SEARCH_WORKS_AUTHOR_LIMIT_CAP)
        author_cap = author_clamp["value"]
        if offset is None:
            window = {"rows": rows_clamp["value"], "cut": None}
        else:
            window = fit_window("offset", offset, SEARCH_WORKS_OFFSET_CAP,
                                f"~{SEARCH_WORKS_OFFSET_CAP} limit Crossref puts on offset + rows",
                                rows, rows_clamp)

        result = _search_works_service({
            "rows": window["rows"],
            "fields": list(fields) if fields else list(SELECTABLE_FIELDS),
            "offset": offset,
            "cursor": cursor_value,
            "sort": sort_value,
            "order": order_value,
            "filter": filter_value,
            **terms,
        })

        works = [_project_work_summary(raw, author_cap) for raw in result["items"]]
        returned = len(works)
        is_cursor_page = cursor_value is not None
        # A token's presence does not mean records remain: Crossref's last partial page still
        # carries one, and it has handed one back on the empty page past the end before.
        next_cursor = result.get("nextCursor") if returned > 0 else None

        notices = []
        restart = cursor_notice(cursor_value)
        if restart:
            notices.append(restart)
        following = (offset or 0) + returned
        if window["cut"]:
            notices.append(
                f"{window['cut']} — the last records offset paging reaches; re-run with "
                f'cursor="*" to reach the records after them.'
                if following >= SEARCH_WORKS_OFFSET_CAP and following < result["totalResults"]
                else f"{window['cut']}.")
        elif rows_clamp["notice"]:
            if is_cursor_page or returned == 0 or following >= result["totalResults"]:
                continuation = ""
            elif following < SEARCH_WORKS_OFFSET_CAP:
                continuation = (f" Pass offset={following} for the next page — the offset after the "
                                f"{returned} records returned, not after the {rows} requested.")
            else:
                continuation = (f" Records past offset {following} are beyond the "
                                f"~{SEARCH_WORKS_OFFSET_CAP} offset limit; re-run with cursor=\"*\" "
                                "to reach them.")
            notices.append(f"{rows_clamp['notice']}{continuation}")
        if author_clamp["notice"]:
            notices.append(author_clamp["notice"])
        if only_blank_terms:
            notices.append(
                "Every search term supplied was blank, so none was sent — this page is an "
                f"unfiltered listing of the whole Crossref works index ({result['totalResults']} "
                "records), not a match. Supply a non-blank query term or filter value to search.")
        if returned == 0:
            total = result["totalResults"]
            if total == 0:
                notices.append("No results matched the query. Try broadening the search terms or "
                               "removing filters.")
            elif is_cursor_page:
                have = "the 1 matching record has" if total == 1 else f"all {total} matching records have"
                notices.append(f"This cursor walk is complete — {have} been returned. nextCursor is "
                               "withheld on this page; stop chaining it.")
            else:
                plural = "record" if total == 1 else "records"
                notices.append(f"Offset {offset or 0} is past the end of this result list — {total} "
                               f"{plural} matched. Request an offset below {total}.")

        cut_works = sum(1 for w in works if w.get("authorCount", 0) > len(w.get("authors", [])))
        payload = {
            "works": works,
            "totalResults": result["totalResults"],
            "returned": returned,
        }
        if next_cursor:
            payload["nextCursor"] = next_cursor
        if cut_works > 0:
            payload["truncated"] = True
            payload["cap"] = author_cap
            widen = (", or raise author_limit to widen the cap here"
                     if author_cap < SEARCH_WORKS_AUTHOR_LIMIT_CAP
                     else f" — {SEARCH_WORKS_AUTHOR_LIMIT_CAP} is the most author_limit applies, so "
                          "a larger value widens nothing here")
            carries = "carries" if cut_works == 1 else "carry"
            noun = "work" if returned == 1 else "works"
            notices.append(
                f"Author lists were capped at {author_cap} per work — {cut_works} of the {returned} "
                f"{noun} on this page {carries} more authors than are shown. Each work reports its "
                "full deposited total as authorCount; call crossref_get_work with that work doi to "
                f"page its whole author list{widen}.")
        if notices:
            payload["notice"] = " ".join(notices)
        return payload

    return _respond(run)


def _project_work_summary(raw, author_cap):
    published = resolve_work_summary_date(raw)
    container_titles = [normalize_markup_text(t)
                        for t in _strings(raw.get("container-title"))]
    out = {"doi": raw.get("DOI")}
    titles = _strings(raw.get("title"))
    if titles:
        out["title"] = normalize_markup_text(titles[0])
    if raw.get("type") is not None:
        out["type"] = raw["type"]
    authors = _dicts(raw.get("author"))
    if authors:
        out["authorCount"] = len(authors)
        out["authors"] = [{
            **({"given": normalize_text(a["given"])} if a.get("given") else {}),
            **({"family": normalize_text(a["family"])} if a.get("family") else {}),
            **({"name": normalize_text(a["name"])} if a.get("name") else {}),
        } for a in authors[:author_cap]]
    if published is not None:
        out["published"] = published
    if container_titles:
        out["containerTitle"] = container_titles[0]
        out["containerTitles"] = container_titles
    out.update(_project_locators(raw))
    if raw.get("ISSN"):
        out["issn"] = raw["ISSN"]
    if raw.get("publisher") is not None:
        out["publisher"] = normalize_text(raw["publisher"])
    member_id = _member_id(raw)
    if member_id is not None:
        out["memberId"] = member_id
    out.update(_project_updates(raw))
    if raw.get("is-referenced-by-count") is not None:
        out["isReferencedByCount"] = raw["is-referenced-by-count"]
    if raw.get("score") is not None:
        out["score"] = raw["score"]
    if raw.get("abstract") is not None:
        out["abstract"] = normalize_markup_text(raw["abstract"])
    return out


def _project_works_page(raw):
    published = resolve_work_summary_date(raw)
    out = {"doi": raw.get("DOI")}
    titles = _strings(raw.get("title"))
    if titles:
        out["title"] = normalize_markup_text(titles[0])
    if raw.get("type") is not None:
        out["type"] = raw["type"]
    if published is not None:
        out["published"] = {"year": published.get("year"), "month": published.get("month")}
    if raw.get("is-referenced-by-count") is not None:
        out["isReferencedByCount"] = raw["is-referenced-by-count"]
    return out


@mcp.tool()
def search_journals(
    query: str | None = None,
    issn: str | None = None,
    include_works: bool = False,
    rows: int = 10,
    offset: int = 0,
    works_offset: int = 0,
    works_cursor: str | None = None,
) -> str:
    """Find Crossref journal records by ISSN or title query. Pass issn for an exact single-journal
    lookup, or query for title search returning up to rows results; title results page with offset
    up to offset + rows = 100000. Set include_works to also return a page of the matched journal's
    most recent works — deposited under any of its ISSNs, whichever one you passed. That list pages
    two ways: works_offset is newest-published first, capped at works_offset + rows = 10000;
    works_cursor has no ceiling and runs newest-registered first, since Crossref will not walk a
    publication-date sort by cursor. Pass works_cursor="*" to start, then chain nextWorksCursor.
    The two cannot be combined. Returns journal metadata: title, publisher, ISSNs with their print
    or electronic form, subjects, DOI counts and per-category deposit coverage. An issn lookup also
    returns DOI counts by issued year."""
    def run():
        _validate_int("rows", rows, 1, ROWS_CEILING)
        _validate_int("offset", offset, 0, NAME_SEARCH_OFFSET_CAP)
        _validate_int("works_offset", works_offset, 0, WORKS_OFFSET_CAP)
        query_value = non_blank(query)
        issn_value = non_blank(issn)
        if query_value is not None and issn_value is not None:
            raise CrossrefError(
                "Provide query or issn, not both — an issn lookup reads one journal, so issn "
                "and query cannot be supplied together.", reason=INVALID_PARAMETER)
        if issn_value is not None and not _ISSN_PATTERN.match(issn_value):
            raise CrossrefError(
                'ISSN must be 8 digits in the format xxxx-xxxx or xxxxxxxx, e.g. "1234-5678".',
                reason=INVALID_PARAMETER)
        only_blank_terms = (query_value is None and issn_value is None
                            and (is_blank(query) or is_blank(issn)))

        rows_clamp = clamp_page_size("rows", rows, SEARCH_JOURNALS_ROWS_CAP)
        if issn_value is None and offset >= NAME_SEARCH_OFFSET_CAP:
            raise CrossrefError(
                f"offset {offset} is at or past the {NAME_SEARCH_OFFSET_CAP}-record ceiling Crossref "
                "puts on offset + rows on journal title search, so no journal page starts there.",
                reason="offset_too_large", data={"offset": offset, "cap": NAME_SEARCH_OFFSET_CAP})
        list_window = ({"rows": rows_clamp["value"], "cut": None} if issn_value
                       else fit_window("offset", offset, NAME_SEARCH_OFFSET_CAP,
                                       f"{NAME_SEARCH_OFFSET_CAP} ceiling Crossref puts on offset + "
                                       "rows on journal title search", rows, rows_clamp))

        works_cursor_value = (works_cursor or "").strip() or None
        if include_works and works_cursor_value is not None and works_offset > 0:
            raise CrossrefError(
                f"works_cursor and works_offset {works_offset} cannot be combined — Crossref rejects "
                "the pair, and the journal works list pages one way or the other.",
                reason="works_cursor_offset_conflict", data={"worksOffset": works_offset})
        if include_works and works_offset >= WORKS_OFFSET_CAP:
            raise CrossrefError(
                f"works_offset {works_offset} is at or past the {WORKS_OFFSET_CAP}-record ceiling "
                "Crossref puts on works_offset + rows on a journal works list, so no works page "
                "starts there.",
                reason="works_offset_too_large",
                data={"worksOffset": works_offset, "cap": WORKS_OFFSET_CAP})
        works_window = (fit_window("works_offset", works_offset, WORKS_OFFSET_CAP,
                                   f"{WORKS_OFFSET_CAP} ceiling Crossref puts on works_offset + "
                                   "rows on a journal works list", rows, rows_clamp)
                        if include_works else {"rows": rows_clamp["value"], "cut": None})

        try:
            journals_result = _search_journals_service(list_window["rows"], offset, query_value, issn_value)
        except _NotFound:
            raise _not_found("issn_not_found", f"No journal found for ISSN: {issn_value}",
                             {"issn": issn_value},
                             "Verify the ISSN format (xxxx-xxxx) and that the journal is registered "
                             "in Crossref, or use a title query instead.") from None

        raw_journals = journals_result["items"]
        journals_total = journals_result["totalResults"]
        list_continuation = next_page_offset(offset, len(raw_journals), journals_total,
                                             NAME_SEARCH_OFFSET_CAP)
        journals = [_project_journal(j, issn_value is not None) for j in raw_journals]

        notices = []
        cap_folded = False

        def flush():
            all_notices = ([rows_clamp["notice"]] if rows_clamp["notice"] and not cap_folded else [])
            all_notices += notices
            return " ".join(all_notices) if all_notices else None

        if only_blank_terms:
            notices.append(
                "Every search term supplied was blank, so none was sent — this page is an "
                f"unfiltered listing of every journal in Crossref ({journals_total} records), not a "
                "match. Supply a non-blank query or issn to search.")
        list_route = "Narrow the query to bring the rest into reach."
        if list_window["cut"]:
            cap_folded = True
            notices.append(
                f"{list_window['cut']} — the last journal page reachable by offset, and "
                f"{journals_total} journals matched. {list_route}"
                if list_continuation["kind"] == "ceiling" else f"{list_window['cut']}.")
        elif list_continuation["kind"] == "ceiling":
            notices.append(
                "This is the last journal page reachable by offset — Crossref caps offset + rows at "
                f"{NAME_SEARCH_OFFSET_CAP} on journal search and {journals_total} journals matched. "
                f"{list_route}")

        payload = {"journals": journals, "journalCount": len(journals), "journalsTotal": journals_total}
        if list_continuation["kind"] == "next":
            payload["nextOffset"] = list_continuation["offset"]

        if not include_works or not journals:
            if not journals:
                notices.append(
                    f"Offset {offset} is past the end of this result list — {journals_total} "
                    f"{'journal' if journals_total == 1 else 'journals'} matched. Request an offset "
                    f"below {journals_total}." if journals_total > 0 else
                    "No journals matched the query. Try a shorter title or check the ISSN format "
                    "(xxxx-xxxx).")
            text = flush()
            if text:
                payload["notice"] = text
            return payload

        if issn_value is None and journals_total > 1:
            candidates = []
            for index, raw in enumerate(raw_journals):
                candidate_issn = raw.get("ISSN-L") or (raw.get("ISSN") or [None])[0]
                candidates.append({
                    "title": journals[index].get("title", "(untitled)"),
                    **({"issn": candidate_issn} if candidate_issn is not None else {}),
                })
            listed = ", ".join(f'"{c["title"]}" ({c.get("issn") or "no ISSN registered"})'
                               for c in candidates)
            partial = len(candidates) < journals_total
            raise CrossrefError(
                f"include_works requires an unambiguous journal. The query matched {journals_total} "
                f"journals{'; this page lists ' + str(len(candidates)) if partial else ''}: {listed}. "
                "Re-run with issn set to one of those ISSNs"
                f"{', or narrow the query if the journal you want is not among them,' if partial else ''}"
                " to fetch its works.",
                reason="ambiguous_journal",
                data={"candidates": candidates, "matchedTotal": journals_total})

        works_issns = readable_issns((raw_journals[0] or {}).get("ISSN") or [])
        if not works_issns:
            notices.append(
                "include_works was requested but skipped: "
                f"\"{journals[0].get('title', '(untitled)')}\" has no well-formed ISSN registered in "
                "Crossref, and the journal works list can only be addressed by ISSN. No works were "
                "looked up — this is not a statement that the journal has none. There is no "
                "alternative identifier to retry with; use crossref_search_works with "
                "query_container_title set to the journal title to find its works instead.")
            text = flush()
            if text:
                payload["notice"] = text
            return payload

        works_result = _get_journal_works(works_issns, works_window["rows"], works_offset,
                                          works_cursor_value)
        recent_works = [_project_works_page(raw) for raw in works_result["items"]]
        payload["recentWorks"] = recent_works
        payload["worksTotal"] = works_result["totalResults"]
        if works_cursor_value is not None:
            restart = cursor_notice(works_cursor_value)
            if restart:
                notices.append(restart)
            if recent_works and works_result.get("nextCursor") is not None:
                payload["nextWorksCursor"] = works_result["nextCursor"]
        else:
            works_continuation = next_page_offset(works_offset, len(recent_works),
                                                 works_result["totalResults"], WORKS_OFFSET_CAP)
            if works_continuation["kind"] == "next":
                payload["nextWorksOffset"] = works_continuation["offset"]
            works_route = ('Re-run with works_cursor="*" and chain nextWorksCursor to read the whole '
                           "list; the walk restarts at the most recently registered work and runs by "
                           "registration date, not publication date.")
            if works_window["cut"]:
                cap_folded = True
                notices.append(
                    f"{works_window['cut']} — the last works page reachable by works_offset, and "
                    f"{works_result['totalResults']} works exist. {works_route}"
                    if works_continuation["kind"] == "ceiling" else f"{works_window['cut']}.")
            overshoot = _works_offset_overshoot(works_offset, len(recent_works),
                                                works_result["totalResults"], "journal's works",
                                                "registered to it")
            if overshoot:
                notices.append(overshoot)
            elif not works_window["cut"] and works_continuation["kind"] == "ceiling":
                notices.append(
                    "This is the last works page reachable by works_offset — Crossref caps "
                    f"works_offset + rows at {WORKS_OFFSET_CAP} on a journal works list and "
                    f"{works_result['totalResults']} works exist. {works_route}")
        text = flush()
        if text:
            payload["notice"] = text
        return payload

    return _respond(run)


def _works_offset_overshoot(offset, returned, total, subject, verb):
    if returned > 0 or offset == 0 or offset < total:
        return None
    if total == 0:
        registered = f"it has no works {verb} in Crossref" if subject.endswith("works") \
            else f"no works in Crossref are {verb} this funder"
    else:
        registered = (f"{total} {'work is' if total == 1 else 'works are'} {verb}. "
                      f"Request a works_offset below {total}")
    return f"works_offset {offset} is past the end of this {subject} list — {registered}."


def _project_journal(raw, with_breakdown):
    coverage = _normalize_coverage(raw.get("coverage"))
    out = {}
    if raw.get("title") is not None:
        out["title"] = normalize_text(raw["title"])
    if raw.get("ISSN-L") is not None:
        out["issnL"] = raw["ISSN-L"]
    if raw.get("ISSN"):
        out["issn"] = raw["ISSN"]
    issn_types = _dicts(raw.get("issn-type"))
    if issn_types:
        out["issnTypes"] = [{"value": t.get("value"), **({"type": t["type"]} if t.get("type") is not None else {})}
                            for t in issn_types]
    if raw.get("publisher") is not None:
        out["publisher"] = normalize_text(raw["publisher"])
    subjects = [normalize_text(s["name"]) for s in _dicts(raw.get("subjects"))
                if isinstance(s.get("name"), str)]
    if subjects:
        out["subjects"] = [{"name": name} for name in subjects]
    counts = raw.get("counts") or {}
    for key, name in (("total-dois", "totalDois"), ("current-dois", "currentDois"),
                      ("backfile-dois", "backfileDois")):
        if counts.get(key) is not None:
            out[name] = counts[key]
    if coverage:
        out["coverage"] = coverage
    by_year = (raw.get("breakdowns") or {}).get("dois-by-issued-year") if with_breakdown else None
    if by_year:
        out["doisByYear"] = sorted(({"year": year, "count": count} for year, count in by_year),
                                   key=lambda entry: entry["year"])
    return out


@mcp.tool()
def search_funders(
    query: str | None = None,
    funder_doi: str | None = None,
    include_works: bool = False,
    rows: int = 10,
    offset: int = 0,
    works_offset: int = 0,
    works_cursor: str | None = None,
) -> str:
    """Find funders registered in the Crossref Funder Registry by name or funder DOI. Pass
    funder_doi for an exact lookup — the full DOI ("10.13039/100000001"), the bare registry ID
    ("100000001"), or either behind a doi: or https://doi.org/ prefix — or query for name search.
    Name results page with offset up to offset + rows = 100000. Set include_works to also return a
    page of the most recent works funded by the matched funder; that list pages by works_offset
    (newest published first, capped at works_offset + rows = 10000) or works_cursor (no ceiling,
    newest registered first). The funded-works list also counts works funded by the funder's
    registry descendants, which a crossref_search_works filter on the ID alone does not. A
    deprecated entry carries replacedBy and the response says so; the replacement is never followed
    automatically."""
    def run():
        _validate_int("rows", rows, 1, ROWS_CEILING)
        _validate_int("offset", offset, 0, NAME_SEARCH_OFFSET_CAP)
        _validate_int("works_offset", works_offset, 0, WORKS_OFFSET_CAP)
        query_value = non_blank(query)
        funder_doi_value = non_blank(funder_doi)
        if query_value is not None and funder_doi_value is not None:
            raise CrossrefError(
                "Provide query or funder_doi, not both — a funder_doi lookup reads one funder, "
                "so funder_doi and query cannot be supplied together.", reason=INVALID_PARAMETER)
        if funder_doi_value is not None and not _FUNDER_DOI_PATTERN.match(funder_doi_value):
            raise CrossrefError(
                'Funder DOI must be the bare registry ID ("100000001") or the full DOI "10.13039/" '
                'followed by digits ("10.13039/100000001"), optionally behind a doi: or '
                "https://doi.org/ prefix.",
                reason=INVALID_PARAMETER)
        only_blank_terms = (query_value is None and funder_doi_value is None
                            and (is_blank(query) or is_blank(funder_doi)))

        if funder_doi_value is None and offset >= NAME_SEARCH_OFFSET_CAP:
            raise CrossrefError(
                f"offset {offset} is at or past the {NAME_SEARCH_OFFSET_CAP}-record ceiling Crossref "
                "puts on offset + rows on funder name search, so no funder page starts there.",
                reason="offset_too_large", data={"offset": offset, "cap": NAME_SEARCH_OFFSET_CAP})
        rows_clamp = {"value": rows, "notice": None}
        list_window = ({"rows": rows, "cut": None} if funder_doi_value
                       else fit_window("offset", offset, NAME_SEARCH_OFFSET_CAP,
                                       f"{NAME_SEARCH_OFFSET_CAP} ceiling Crossref puts on offset + "
                                       "rows on funder name search", rows, rows_clamp))

        works_cursor_value = (works_cursor or "").strip() or None
        if include_works and works_cursor_value is not None and works_offset > 0:
            raise CrossrefError(
                f"works_cursor and works_offset {works_offset} cannot be combined — Crossref rejects "
                "the pair, and the funded-works list pages one way or the other.",
                reason="works_cursor_offset_conflict", data={"worksOffset": works_offset})
        if include_works and works_offset >= WORKS_OFFSET_CAP:
            raise CrossrefError(
                f"works_offset {works_offset} is at or past the {WORKS_OFFSET_CAP}-record ceiling "
                "Crossref puts on works_offset + rows on a funded-works list, so no works page "
                "starts there.",
                reason="works_offset_too_large",
                data={"worksOffset": works_offset, "cap": WORKS_OFFSET_CAP})
        works_window = (fit_window("works_offset", works_offset, WORKS_OFFSET_CAP,
                                   f"{WORKS_OFFSET_CAP} ceiling Crossref puts on works_offset + "
                                   "rows on a funded-works list", rows, rows_clamp)
                        if include_works else {"rows": rows, "cut": None})

        try:
            funders_result = _search_funders_service(list_window["rows"], offset, query_value,
                                                     funder_doi_value)
        except _NotFound:
            raise _not_found("funder_not_found", f"No funder found for DOI: {funder_doi_value}",
                             {"funderDoi": funder_doi_value},
                             'Verify the registry ID (100000001) or full funder DOI '
                             '(10.13039/100000001) is correct, or use a name query instead.') from None

        raw_funders = funders_result["items"]
        funders_total = funders_result["totalResults"]
        list_continuation = next_page_offset(offset, len(raw_funders), funders_total,
                                             NAME_SEARCH_OFFSET_CAP)
        funders = [_project_funder(f, funder_doi_value is not None) for f in raw_funders]

        notices = []
        if only_blank_terms:
            notices.append(
                "Every search term supplied was blank, so none was sent — this page is an "
                f"unfiltered listing of every funder in the Funder Registry ({funders_total} "
                "records), not a match. Supply a non-blank query or funder_doi to search.")
        deprecation = _deprecation_notice(funders)
        if deprecation:
            notices.append(deprecation)
        list_route = "Narrow the query to bring the rest into reach."
        if list_window["cut"]:
            notices.append(
                f"{list_window['cut']} — the last funder page reachable by offset, and "
                f"{funders_total} funders matched. {list_route}"
                if list_continuation["kind"] == "ceiling" else f"{list_window['cut']}.")
        elif list_continuation["kind"] == "ceiling":
            notices.append(
                "This is the last funder page reachable by offset — Crossref caps offset + rows at "
                f"{NAME_SEARCH_OFFSET_CAP} on funder search and {funders_total} funders matched. "
                f"{list_route}")

        payload = {"funders": funders, "funderCount": len(funders), "fundersTotal": funders_total}
        if list_continuation["kind"] == "next":
            payload["nextOffset"] = list_continuation["offset"]

        if not include_works or not funders:
            if not funders:
                notices.append(
                    f"Offset {offset} is past the end of this result list — {funders_total} "
                    f"{'funder' if funders_total == 1 else 'funders'} matched. Request an offset "
                    f"below {funders_total}." if funders_total > 0 else
                    'No funders matched the query. Try a name-based query or verify the funder DOI '
                    'is a registry ID like "100000001" or "10.13039/100000001".')
            if notices:
                payload["notice"] = " ".join(notices)
            return payload

        if funder_doi_value is None and funders_total > 1:
            candidates = [{
                "name": funders[index].get("name", "(unnamed)"),
                **({"id": raw["id"]} if raw.get("id") is not None else {}),
            } for index, raw in enumerate(raw_funders)]
            listed = ", ".join(f'"{c["name"]}" ({c.get("id") or "no registry ID"})'
                               for c in candidates)
            partial = len(candidates) < funders_total
            raise CrossrefError(
                f"include_works requires an unambiguous funder. The query matched {funders_total} "
                f"funders{'; this page lists ' + str(len(candidates)) if partial else ''}: {listed}. "
                "Re-run with funder_doi set to one of those registry IDs"
                f"{', or narrow the query if the funder you want is not among them,' if partial else ''}"
                " to fetch its funded works.",
                reason="ambiguous_funder",
                data={"candidates": candidates, "matchedTotal": funders_total})

        funder_id = raw_funders[0].get("id") or funder_doi_value
        if not funder_id:
            notices.append(
                "include_works was requested but skipped: "
                f"\"{funders[0].get('name', '(unnamed)')}\" has no registry ID in the Crossref "
                "Funder Registry, and the funded-works list can only be addressed by that ID. "
                "No works were looked up — this is not a statement that the funder has none. "
                "There is no alternative identifier to retry with; call crossref_search_funders "
                "with funder_doi set to the funder's registry ID to fetch its works instead.")
            payload["notice"] = " ".join(notices)
            return payload

        works_result = _get_funder_works(funder_id, works_window["rows"], works_offset,
                                         works_cursor_value)
        funded_works = [_project_works_page(raw) for raw in works_result["items"]]
        payload["fundedWorks"] = funded_works
        payload["fundedWorksTotal"] = works_result["totalResults"]
        if works_cursor_value is not None:
            restart = cursor_notice(works_cursor_value)
            if restart:
                notices.append(restart)
            if funded_works and works_result.get("nextCursor") is not None:
                payload["nextWorksCursor"] = works_result["nextCursor"]
        else:
            works_continuation = next_page_offset(works_offset, len(funded_works),
                                                 works_result["totalResults"], WORKS_OFFSET_CAP)
            if works_continuation["kind"] == "next":
                payload["nextWorksOffset"] = works_continuation["offset"]
            works_route = ('Re-run with works_cursor="*" and chain nextWorksCursor to read the whole '
                           "list; the walk restarts at the most recently registered work and runs by "
                           "registration date, not publication date.")
            if works_window["cut"]:
                notices.append(
                    f"{works_window['cut']} — the last works page reachable by works_offset, and "
                    f"{works_result['totalResults']} works exist. {works_route}"
                    if works_continuation["kind"] == "ceiling" else f"{works_window['cut']}.")
            overshoot = _works_offset_overshoot(works_offset, len(funded_works),
                                                works_result["totalResults"], "funded-works",
                                                "registered against this funder")
            if overshoot:
                notices.append(overshoot)
            elif not works_window["cut"] and works_continuation["kind"] == "ceiling":
                notices.append(
                    "This is the last works page reachable by works_offset — Crossref caps "
                    f"works_offset + rows at {WORKS_OFFSET_CAP} on a funded-works list and "
                    f"{works_result['totalResults']} works exist. {works_route}")
        if notices:
            payload["notice"] = " ".join(notices)
        return payload

    return _respond(run)


def _project_funder(raw, with_descendants):
    out = {}
    if raw.get("id") is not None:
        out["id"] = raw["id"]
    if raw.get("name") is not None:
        out["name"] = normalize_text(raw["name"])
    alt_names = _strings(raw.get("alt-names"))
    if alt_names:
        out["altNames"] = [normalize_text(n) for n in alt_names]
    if raw.get("location") is not None:
        out["country"] = normalize_text(raw["location"])
    if raw.get("uri") is not None:
        out["uri"] = raw["uri"]
    if raw.get("work-count") is not None:
        out["worksCount"] = raw["work-count"]
    if raw.get("replaced-by"):
        out["replacedBy"] = raw["replaced-by"]
    if raw.get("replaces"):
        out["replaces"] = raw["replaces"]
    if with_descendants and raw.get("descendants"):
        out["descendants"] = raw["descendants"]
    return out


def _deprecation_notice(funders):
    deprecated = [f for f in funders if f.get("replacedBy")]
    if not deprecated:
        return None
    listed = "; ".join(f'"{f.get("name") or f.get("id") or "(unnamed)"}" '
                       f'({f.get("id") or "no registry ID"}) → {", ".join(f["replacedBy"])}'
                       for f in deprecated)
    subject = ("One returned funder is" if len(deprecated) == 1
               else f"{len(deprecated)} returned funders are")
    return (f"{subject} deprecated in the Crossref Funder Registry and superseded by another entry: "
            f"{listed}. A deprecated entry keeps only the works registered against its own ID, so "
            "its work counts and funded-works list undercount the current funder. Re-run with "
            "funder_doi set to the superseding registry ID for the current record — this response "
            "was not redirected.")


@mcp.tool()
def get_member(member_id: int) -> str:
    """Resolve a Crossref member ID to its publisher record: primary name, alternate imprint names,
    owned DOI prefixes, registered DOI counts, a per-work-type breakdown and per-category metadata
    deposit coverage. Members are the organizations that register DOIs with Crossref. The member
    that holds a DOI now is the memberId crossref_get_work returns for it."""
    def run():
        _validate_int("member_id", member_id, 1, 2 ** 53)
        raw = _get_single("/members/" + _quote(member_id))
        if raw is None:
            raise _not_found("member_not_found", f"No Crossref member for ID: {member_id}",
                             {"memberId": member_id},
                             "Verify the member ID, or read the current member of a DOI from the "
                             "memberId crossref_get_work returns for it.")
        primary_name = (normalize_text(raw["primary-name"])
                        if raw.get("primary-name") is not None else None)
        names = []
        for name in _strings(raw.get("names")):
            if not name:
                continue
            text = normalize_text(name)
            if text not in names:
                names.append(text)
        names = [n for n in names if n != primary_name]
        counts = raw.get("counts")
        projected_counts = {}
        if counts:
            for key, name in (("total-dois", "totalDois"), ("current-dois", "currentDois"),
                              ("backfile-dois", "backfileDois")):
                if counts.get(key) is not None:
                    projected_counts[name] = counts[key]
        works_by_type = _normalize_works_by_type((raw.get("counts-type") or {}).get("all"))
        coverage = _normalize_coverage(raw.get("coverage"))
        result = {"id": raw.get("id", member_id)}
        if primary_name is not None:
            result["primaryName"] = primary_name
        if names:
            result["names"] = names
        if raw.get("location") is not None:
            result["location"] = normalize_text(raw["location"])
        if raw.get("prefixes"):
            result["prefixes"] = raw["prefixes"]
        if projected_counts:
            result["counts"] = projected_counts
        if works_by_type:
            result["worksByType"] = works_by_type
        if coverage:
            result["coverage"] = coverage
        flags = raw.get("flags") or {}
        if flags.get("deposits") is not None:
            result["deposits"] = flags["deposits"]
        if flags.get("deposits-articles") is not None:
            result["depositsArticles"] = flags["deposits-articles"]
        return result

    return _respond(run)


def _normalize_works_by_type(all_counts):
    if not all_counts:
        return []
    entries = [{"type": type_, "count": count} for type_, count in all_counts.items() if count > 0]
    return sorted(entries, key=lambda entry: -entry["count"])


@mcp.tool()
def get_prefix(prefix: str) -> str:
    """Resolve a DOI prefix — the registrant portion of a DOI, e.g. "10.1038" — to the Crossref
    member its prefix record names: the publisher name and numeric member ID. That member is the
    prefix's registrant, so for a title transferred to another publisher it is not the member
    holding the DOI now; crossref_get_work's memberId names that one."""
    def run():
        if not _PREFIX_PATTERN.match(prefix or ""):
            raise CrossrefError(
                'DOI prefix must be "10." followed by digits, e.g. "10.1038". Pass the registrant '
                "prefix only — no \"/suffix\".",
                reason=INVALID_PARAMETER)
        raw = _get_single("/prefixes/" + _quote(prefix))
        if raw is None:
            raise _not_found("prefix_not_found", f"No Crossref member owns prefix: {prefix}",
                             {"prefix": prefix},
                             'Verify the prefix (the "10.NNNN" portion of a DOI), or use '
                             "crossref_search_works to find the work and its publisher.")
        member_id = _trailing_id(raw.get("member"))
        resolved = _trailing_segment(raw.get("prefix"))
        result = {"prefix": resolved if resolved is not None else prefix}
        if raw.get("name") is not None:
            result["ownerName"] = normalize_text(raw["name"])
        if member_id is not None:
            result["memberId"] = member_id
        return result

    return _respond(run)


def _trailing_id(uri):
    if not uri:
        return None
    match = re.search(r"(\d+)/?$", uri)
    return int(match.group(1)) if match else None


def _trailing_segment(uri):
    if not uri:
        return None
    trimmed = uri.rstrip("/")
    index = trimmed.rfind("/")
    return trimmed[index + 1:] if index >= 0 else trimmed


if __name__ == "__main__":
    mcp.run()
