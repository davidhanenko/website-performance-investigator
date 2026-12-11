import json
import re
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup, Tag

from wpi.evidence.models import EvidenceItem
from wpi.evidence.trace_extract import site

SCRIPT_RESULT = re.compile(r"```json\n(.*)\n```", re.DOTALL)
LANDMARKS = {"header", "nav", "main", "footer",
             "section", "aside", "form", "dialog"}
CODE_FILES = (".js", ".mjs", ".css")


def page_html(dom_text: str) -> str:
    # evaluate_script wraps the returned value in a ```json block
    return json.loads(SCRIPT_RESULT.search(dom_text).group(1))


def file_key(url: str) -> tuple[str | None, str]:
    # host + file name: survives ?ver= and version folders that change between runs
    parts = urlsplit(url)
    return parts.hostname, parts.path.rsplit("/", 1)[-1]


def nearest_section(tag: Tag) -> Tag | None:
    parents = [p for p in tag.parents if p.name not in (
        "body", "html", "[document]")]
    landmark = next(
        (p for p in parents if p.name in LANDMARKS or p.get("aria-label")), None)
    return landmark or next((p for p in parents if p.get("id")), None)


def section_id(section: Tag) -> str:
    label = section.get("id") or section.get(
        "aria-label") or f"at {section.sourceline} {section.sourcepos}"
    return "src.section." + re.sub(r"[^a-z0-9]+", "-", f"{section.name} {label}".lower()).strip("-")


def describe(section: Tag) -> dict:
    heading = section.find(["h1", "h2", "h3"])
    strings = section.find_all(string=True)
    text = " ".join(s.strip() for s in strings if s.strip()
                    and s.parent.name not in ("script", "style"))
    return {
        "tag": section.name,
        "id": section.get("id"),
        "class": " ".join(section.get("class", [])[:3]),
        "aria_label": section.get("aria-label"),
        "heading": heading.get_text(" ", strip=True)[:80] if heading else None,
        "text": text[:80],
    }


def loading(tag: Tag) -> str:
    if tag.name == "link":
        media = tag.get("media", "all")
        return "blocking" if media in ("all", "screen") else f"media {media}"
    for attr in ("async", "defer"):
        if tag.has_attr(attr):
            return attr
    return "module" if tag.get("type") == "module" else "sync"


class SourceMap:
    def __init__(self, html: str, page_url: str):
        self.soup = BeautifulSoup(html, "html.parser")
        self.page_url = page_url
        tags = self.soup.select("script[src], link[rel=stylesheet][href]")
        self.tags = {
            file_key(urljoin(page_url, t.get("src") or t["href"])): t for t in tags}
        self.sections: dict[str, dict] = {}
        self.files: list[EvidenceItem] = []
        self.unmapped: list[dict] = []

    def add_section(self, section: Tag, what: str, evidence_ids: list[str]) -> str:
        key = section_id(section)
        entry = self.sections.setdefault(
            key, {**describe(section), "contains": [], "evidence_ids": []})
        entry["contains"].append(what)
        entry["evidence_ids"] += [i for i in evidence_ids if i not in entry["evidence_ids"]]
        return key

    def map_element(self, selector: str, evidence_id: str) -> None:
        element = self.soup.select_one(selector)
        section = element and nearest_section(element)
        if section is None:
            reason = (
                "selector not found in our page" if element is None else "no landmark around it"
            )
            self.unmapped.append({"selector": selector, "evidence_ids": [
                                 evidence_id], "reason": reason})
            return
        self.add_section(section, selector, [evidence_id])

    def map_file(self, url: str, evidence_ids: list[str]) -> None:
        tag = self.tags.get(file_key(url))
        if tag is None:
            reason = "no tag in the page: added at runtime"
            self.unmapped.append(
                {"url": url, "evidence_ids": evidence_ids, "reason": reason})
            return
        in_head = tag.find_parent("head") is not None
        section = None if in_head else nearest_section(tag)
        data = {
            "url": url,
            "party": "first" if site(url) == site(self.page_url) else "third",
            "tag": tag.name,
            "placement": "head" if in_head else "body",
            "loading": loading(tag),
            "section": section and self.add_section(section, url, evidence_ids),
            "evidence_ids": evidence_ids,
        }
        n = len(self.files) + 1
        self.files.append(EvidenceItem(
            id=f"src.file.{n}", source="source", kind="file", data=data))

    def items(self) -> list[EvidenceItem]:
        sections = [
            EvidenceItem(id=key, source="source", kind="section",
                         data={"name": None, **data})
            for key, data in self.sections.items()
        ]
        unmapped = [
            EvidenceItem(id="src.unmapped", source="source",
                         kind="unmapped", data={"items": self.unmapped})
        ] if self.unmapped else []
        return sections + self.files + unmapped


def targets(items: list[EvidenceItem]) -> tuple[dict[str, str], dict[str, list[str]]]:
    # selectors and page files the evidence points at, each with the ids that point at it
    selectors, urls = {}, {}
    for item in items:
        if item.data.get("selector"):
            selectors[item.data["selector"]] = item.id
        for file in item.data.get("files", []) + item.data.get("chain", []):
            url = file.get("url", "")
            if urlsplit(url).path.endswith(CODE_FILES):
                urls.setdefault(url, []).append(item.id)
    return selectors, urls


def build_source_items(html: str, page_url: str, items: list[EvidenceItem]) -> list[EvidenceItem]:
    source = SourceMap(html, page_url)
    selectors, urls = targets(items)
    for selector, evidence_id in selectors.items():
        source.map_element(selector, evidence_id)
    for url, evidence_ids in urls.items():
        source.map_file(url, evidence_ids)
    return source.items()
