"""Article HTML -> lightweight Markdown, for handing the text to an LLM.

Only what reading needs: headings, paragraphs, lists, quotes, emphasis.
Links keep their text (URLs would mostly be noise), images and scripts go.
"""
import re
from html.parser import HTMLParser

BLOCK = {"p", "div", "section", "article", "header", "footer", "figure", "figcaption",
         "table", "tr", "pre", "ul", "ol", "dl", "dt", "dd", "hr"}
SKIP = {"script", "style", "noscript", "svg", "button", "form", "iframe", "nav"}


class _Md(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.skip = 0
        self.lists: list[str] = []  # "ul" / "ol" stack
        self.counters: list[int] = []
        self.quote = 0

    def _nl(self, n: int = 2) -> None:
        self.out.append("\n" * n)

    def handle_starttag(self, tag, attrs):
        if tag in SKIP:
            self.skip += 1
        if self.skip:
            return
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self._nl()
            self.out.append("#" * int(tag[1]) + " ")
        elif tag in ("ul", "ol"):
            self.lists.append(tag)
            self.counters.append(0)
            self._nl(1)
        elif tag == "li":
            self._nl(1)
            indent = "  " * (len(self.lists) - 1)
            if self.lists and self.lists[-1] == "ol":
                self.counters[-1] += 1
                self.out.append(f"{indent}{self.counters[-1]}. ")
            else:
                self.out.append(f"{indent}- ")
        elif tag == "blockquote":
            self.quote += 1
            self._nl()
        elif tag == "br":
            self._nl(1)
        elif tag in ("strong", "b"):
            self.out.append("**")
        elif tag in ("em", "i"):
            self.out.append("_")
        elif tag in BLOCK:
            self._nl()

    def handle_endtag(self, tag):
        if tag in SKIP:
            self.skip = max(0, self.skip - 1)
            return
        if self.skip:
            return
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6") or tag in BLOCK:
            self._nl()
        elif tag in ("ul", "ol"):
            if self.lists:
                self.lists.pop()
                self.counters.pop()
            self._nl()
        elif tag == "blockquote":
            self.quote = max(0, self.quote - 1)
            self._nl()
        elif tag in ("strong", "b"):
            self.out.append("**")
        elif tag in ("em", "i"):
            self.out.append("_")

    def handle_data(self, data):
        if self.skip:
            return
        data = re.sub(r"\s+", " ", data)
        if self.quote and data.strip() and (not self.out or self.out[-1].endswith("\n")):
            self.out.append("> " * self.quote)
            data = data.lstrip()
        if data.strip() or (self.out and not self.out[-1].endswith((" ", "\n"))):
            self.out.append(data)


def html_to_markdown(html: str) -> str:
    p = _Md()
    p.feed(html)
    p.close()
    text = "".join(p.out)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n[ \t]+(?![ \t]*[-\d>])", "\n", text)
    text = re.sub(r"\*\*\s*\*\*|_\s*_", "", text)  # empty emphasis
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()
