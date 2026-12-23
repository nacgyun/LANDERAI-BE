"""Extract deterministic structural features from HTML strings.

Feature definitions:

* html_size_bytes: UTF-8 byte size of the HTML string.
* element_count: number of HTML start tags, including void elements.
* dom_max_depth: deepest element nesting level, with <html> at depth 1.
* section_count: number of <section> elements.
* script_size_bytes: UTF-8 byte size of inline JavaScript contents.
* event_listener_count: addEventListener(...) calls plus inline on* attributes.
* css_rule_count: qualified style rules, including rules inside @media-like
  grouping blocks, but excluding at-rules and keyframe step blocks.
* css_variable_count: number of distinct custom property declarations (--name:).
* keyframe_count: number of @keyframes or @-webkit-keyframes declarations.
* media_query_count: number of @media declarations.
"""

from __future__ import annotations

import re
from html.parser import HTMLParser


FEATURE_SCHEMA_VERSION = "v1"


VOID_ELEMENTS = {
    "area",
    "base",
    "br",
    "col",
    "embed",
    "hr",
    "img",
    "input",
    "link",
    "meta",
    "param",
    "source",
    "track",
    "wbr",
}

EVENT_HANDLER_ATTRIBUTE = re.compile(r"^on[a-z][a-z0-9_-]*$", re.IGNORECASE)
ADD_EVENT_LISTENER = re.compile(r"\.\s*addEventListener\s*\(")
CSS_COMMENT = re.compile(r"/\*.*?\*/", re.DOTALL)
CSS_VARIABLE_DECLARATION = re.compile(r"(?<![-\w])(--[-\w]+)\s*:")
KEYFRAMES_AT_RULE = re.compile(r"^@(?:-webkit-)?keyframes\b", re.IGNORECASE)
MEDIA_AT_RULE = re.compile(r"^@media\b", re.IGNORECASE)
GROUPING_AT_RULE = re.compile(
    r"^@(media|supports|layer|container|scope|document)\b", re.IGNORECASE
)


class FeatureHTMLParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[str] = []
        self.element_count = 0
        self.dom_max_depth = 0
        self.section_count = 0
        self.inline_event_listener_count = 0
        self.style_chunks: list[str] = []
        self.script_chunks: list[str] = []
        self._style_depth = 0
        self._script_depth = 0

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        tag = tag.lower()
        self.element_count += 1
        self.dom_max_depth = max(self.dom_max_depth, len(self.stack) + 1)
        if tag == "section":
            self.section_count += 1
        self.inline_event_listener_count += sum(
            1 for name, _ in attrs if EVENT_HANDLER_ATTRIBUTE.match(name)
        )

        if tag == "style":
            self._style_depth += 1
        elif tag == "script":
            self._script_depth += 1

        if tag not in VOID_ELEMENTS:
            self.stack.append(tag)

    def handle_startendtag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        tag = tag.lower()
        self.element_count += 1
        self.dom_max_depth = max(self.dom_max_depth, len(self.stack) + 1)
        if tag == "section":
            self.section_count += 1
        self.inline_event_listener_count += sum(
            1 for name, _ in attrs if EVENT_HANDLER_ATTRIBUTE.match(name)
        )

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag == "style" and self._style_depth:
            self._style_depth -= 1
        elif tag == "script" and self._script_depth:
            self._script_depth -= 1

        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index] == tag:
                del self.stack[index:]
                break

    def handle_data(self, data: str) -> None:
        if self._style_depth:
            self.style_chunks.append(data)
        if self._script_depth:
            self.script_chunks.append(data)


def _find_matching_brace(css: str, opening_index: int) -> int:
    depth = 1
    quote: str | None = None
    escaped = False

    for index in range(opening_index + 1, len(css)):
        char = css[index]
        if quote:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = None
            continue

        if char in {'"', "'"}:
            quote = char
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return index

    return len(css)


def _find_next_block(css: str, start: int, end: int) -> tuple[int, int] | None:
    quote: str | None = None
    escaped = False
    parentheses = 0
    brackets = 0

    for index in range(start, end):
        char = css[index]
        if quote:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = None
            continue

        if char in {'"', "'"}:
            quote = char
        elif char == "(":
            parentheses += 1
        elif char == ")" and parentheses:
            parentheses -= 1
        elif char == "[":
            brackets += 1
        elif char == "]" and brackets:
            brackets -= 1
        elif char == "{" and not parentheses and not brackets:
            return index, _find_matching_brace(css, index)

    return None


def count_css_rules(css: str) -> int:
    """Count qualified style rules while excluding at-rules/keyframe steps."""

    css = CSS_COMMENT.sub("", css)

    def count_range(start: int, end: int) -> int:
        count = 0
        cursor = start
        statement_start = start

        while cursor < end:
            block = _find_next_block(css, cursor, end)
            if block is None:
                break
            opening, closing = block

            # Ignore any completed declaration/at-rule before this block.
            last_semicolon = css.rfind(";", statement_start, opening)
            if last_semicolon >= statement_start:
                statement_start = last_semicolon + 1

            prelude = css[statement_start:opening].strip()
            if prelude:
                if KEYFRAMES_AT_RULE.match(prelude):
                    pass
                elif GROUPING_AT_RULE.match(prelude):
                    count += count_range(opening + 1, min(closing, end))
                elif not prelude.startswith("@"):
                    count += 1

            cursor = min(closing + 1, end)
            statement_start = cursor

        return count

    return count_range(0, len(css))


def extract_page_features(html: str, category: str) -> dict[str, int | str]:
    if not html.strip():
        raise ValueError("HTML must not be empty")

    if not category.strip():
        raise ValueError("Category must not be empty")

    parser = FeatureHTMLParser()
    parser.feed(html)
    parser.close()

    css = "\n".join(parser.style_chunks)
    script = "".join(parser.script_chunks)
    css_without_comments = CSS_COMMENT.sub("", css)

    return {
        "category": category,
        "html_size_bytes": len(html.encode("utf-8")),
        "element_count": parser.element_count,
        "dom_max_depth": parser.dom_max_depth,
        "section_count": parser.section_count,
        "script_size_bytes": len(script.encode("utf-8")),
        "event_listener_count": (
            len(ADD_EVENT_LISTENER.findall(script))
            + parser.inline_event_listener_count
        ),
        "css_rule_count": count_css_rules(css),
        "css_variable_count": len(
            set(CSS_VARIABLE_DECLARATION.findall(css_without_comments))
        ),
        "keyframe_count": len(
            re.findall(
                r"@(?:-webkit-)?keyframes\b", css_without_comments, re.IGNORECASE
            )
        ),
        "media_query_count": len(
            re.findall(r"@media\b", css_without_comments, re.IGNORECASE)
        ),
    }
