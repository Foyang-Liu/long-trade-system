"""Turns SEC filings into plain text and finds a section in it."""
import re
from html.parser import HTMLParser

PART_LENGTH = 20_000  # Characters, about 7,500 tokens.
SKIPPED = {"script", "style", "head", "ix:header"}  # ix:header holds the figures for machines, not for readers.
NEW_LINE = {"p", "div", "tr", "br", "li", "h1", "h2", "h3", "h4", "h5", "h6", "table", "hr"}
LONGEST_HEADING = 150  # Characters
ITEM = re.compile(r"(part\s+[iv]+\W+)?item\s+(?P<number>\d+[a-c]?)\b", re.IGNORECASE)
FIGURES = re.compile(r"[$%]|\d$")  # A line of a table, or of a table of contents, and not a title.


class _Reader(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.pieces: list[str] = []
        self._skipping = 0

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag in SKIPPED:
            self._skipping += 1
        elif tag in NEW_LINE:
            self.pieces.append("\n")
        elif tag in ("td", "th"):
            self.pieces.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag in SKIPPED:
            self._skipping = max(self._skipping - 1, 0)
        elif tag in NEW_LINE:
            self.pieces.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skipping:
            self.pieces.append(data.replace("\n", " "))


def plain_text(document: str) -> str:
    if re.search(r"<(html|body|div|p|table)\b", document[:50_000], re.IGNORECASE):
        reader = _Reader()
        reader.feed(document)
        reader.close()
        document = "".join(reader.pieces)
    lines = (" ".join(line.split()) for line in document.splitlines())
    return "\n".join(line for line in lines if line)


def section_start(text: str, title: str) -> int | None:
    """Where the section with this title begins. A title also stands in the table of contents, so the longest
    section wins.

    Numbered titles such as "Item 1A. Risk Factors" come first, then lines that begin with the words, then lines that
    only mention them.
    """
    wanted = _simple(" ".join(title.split()))
    if not wanted:
        return None
    numbered, beginning, others, items, item, position = [], [], [], [], "", 0
    for line in text.split("\n"):
        if len(line) <= LONGEST_HEADING:
            simple, match = _simple(line), ITEM.match(line)
            # Some companies print the title on every page.
            repeated = match is not None and match["number"].lower() == item
            if match and not repeated:
                item = match["number"].lower()
                items.append(position)
            if wanted in simple and not repeated and not FIGURES.search(line):
                (numbered if match else beginning if simple.startswith(wanted) else others).append(position)
        position += len(line) + 1
    ends = [*items, len(text) + 1]
    return max(numbered or beginning or others, key=lambda start: next(end for end in ends if end > start) - start,
               default=None)


def _simple(text: str) -> str:
    """Filings write a curved apostrophe where Claude types a straight one."""
    return text.lower().replace("\u2019", "'")


def part(text: str, number: int) -> str:
    return text[(number - 1) * PART_LENGTH:number * PART_LENGTH]


def count_parts(text: str) -> int:
    return max(-(-len(text) // PART_LENGTH), 1)
