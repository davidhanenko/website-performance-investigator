"""Page sections: find the elements the evidence points at in the live page, as in the Inspect
panel, and let a model name the part of the page each one is in."""
import asyncio
import json
import re
from pathlib import Path

from langchain_core.messages import HumanMessage, SystemMessage
from mcp import ClientSession
from pydantic import BaseModel, Field

from wpi.config import settings
from wpi.evidence.interactions import find_uid
from wpi.evidence.models import Device, EvidenceItem
from wpi.evidence.source import SCRIPT_RESULT
from wpi.evidence.trace import call_text, navigate, open_page
from wpi.llm import get_model, image_block
from wpi.runs import append_jsonl

MAX_SECTIONS = 8

# Chrome's debug name for an element: DIV id='main' class='hero dark'
DEBUG_NAME = re.compile(r"^([A-Za-z][\w-]*)(?: id='([^']*)')?(?: class='([^']*)')?")

# runs in the page: scrolls the element into view and returns what the Inspect panel would show
ELEMENT_FACTS = """(el) => {
  if (!el) return null;
  el.scrollIntoView({block: "center"});
  const box = el.getBoundingClientRect();
  const describe = (e) => ({tag: e.tagName.toLowerCase(), id: e.id || null,
    classes: [...e.classList].slice(0, 5), label: e.getAttribute("aria-label")});
  const parents = [];
  for (let p = el.parentElement; p && p !== document.body && parents.length < 4;
       p = p.parentElement) {
    parents.push(describe(p));
  }
  const area = el.closest("section, header, footer, nav, aside, article, main, form, dialog");
  return {
    ...describe(el),
    text: (el.innerText || el.getAttribute("alt") || "").trim().slice(0, 120),
    parents,
    nearest_heading: area?.querySelector("h1, h2, h3")?.innerText.trim().slice(0, 80) || null,
    box_on_screen: {x: Math.round(box.left), y: Math.round(box.top),
                    width: Math.round(box.width), height: Math.round(box.height)},
    page_y: Math.round(box.top + scrollY),
  };
}"""

NAME_SYSTEM = """You name the part of a web page each element is in, the way a developer would \
say it to a colleague: "hero banner at the top", "cookie banner at the bottom", "main menu", \
"product carousel below the hero". For each element you get the facts DevTools shows (tag, \
classes, text, parents, nearest heading, how far down the page it is, its box on the screen) and \
a screenshot of the screen with the element in view. Name what a visitor sees, not the HTML."""


class ElementRef(BaseModel):
    evidence_id: str
    # how the evidence points at it: a CSS selector, or a control's role and name
    selector: str | None = None
    role: str | None = None
    name: str | None = None

    def label(self) -> str:
        return self.selector or f'{self.role} "{self.name}"'


class Section(BaseModel):
    id: str
    evidence_ids: list[str]
    element: str
    section: str | None = None
    facts: dict | None = None
    screenshot: str | None = None
    error: str | None = None


class SectionName(BaseModel):
    n: int = Field(description="The element's number")
    section: str = Field(description="The part of the page, a few words")


class SectionNames(BaseModel):
    sections: list[SectionName]


def css_escape(name: str) -> str:
    return re.sub(r"([^\w-])", r"\\\1", name)


def selector_from_debug_name(name: str | None) -> str | None:
    match = DEBUG_NAME.match(name or "")
    # #text and ::after have no element of their own to find
    if not match:
        return None
    tag, element_id, classes = match.groups()
    selector = tag.lower()
    if element_id:
        selector += "#" + css_escape(element_id)
    if classes:
        selector += "".join("." + css_escape(c) for c in classes.split())
    return selector


def element_refs(items: list[EvidenceItem], metrics: set[str]) -> list[ElementRef]:
    by_id = {item.id: item.data for item in items}
    refs = []
    if "lcp" in metrics:
        psi = by_id.get("psi.lab.lcp-element", {})
        trace_element = by_id.get("trace.insight.lcp_breakdown", {}).get("element")
        trace = selector_from_debug_name(trace_element)
        if psi.get("selector"):
            refs.append(ElementRef(evidence_id="psi.lab.lcp-element", selector=psi["selector"]))
        elif trace:
            refs.append(ElementRef(evidence_id="trace.insight.lcp_breakdown", selector=trace))
    if "cls" in metrics:
        for shift in by_id.get("psi.lab.layout-shifts", {}).get("shifts", []):
            refs.append(ElementRef(evidence_id="psi.lab.layout-shifts", selector=shift["selector"]))
        for shift in by_id.get("trace.insight.cls_culprits", {}).get("shifts", []):
            for name in shift["elements"]:
                if selector := selector_from_debug_name(name):
                    refs.append(ElementRef(evidence_id="trace.insight.cls_culprits",
                                           selector=selector))
    if "inp" in metrics:
        for item in items:
            if item.source == "interaction" and item.data["inp_ms"] is not None:
                refs.append(ElementRef(evidence_id=item.id, role=item.data["role"],
                                       name=item.data["name"]))
    unique = list({(r.evidence_id, r.label()): r for r in refs}.values())
    return unique[:MAX_SECTIONS]


async def element_facts(session: ClientSession, page: int, ref: ElementRef,
                        snapshot: str) -> dict | None:
    if ref.selector:
        # an invalid selector finds nothing instead of failing the call
        find = (f"() => ({ELEMENT_FACTS})((() => {{ try {{ return document.querySelector("
                f"{json.dumps(ref.selector)}); }} catch {{ return null; }} }})())")
        args = {"function": find}
    else:
        uid = find_uid(snapshot, ref.role, ref.name)
        if uid is None:
            return None
        args = {"function": ELEMENT_FACTS, "args": [uid]}
    try:
        text = await call_text(session, "evaluate_script", {"pageId": page, **args})
    # a script that fails for one element loses that element, not the others
    except RuntimeError:
        return None
    return json.loads(SCRIPT_RESULT.search(text).group(1))


def same_element(a: dict, b: dict) -> bool:
    # two refs (a PageSpeed selector and a Chrome debug name) can find the same element
    return (a["tag"], a["page_y"], a["box_on_screen"]["width"]) == (
        b["tag"], b["page_y"], b["box_on_screen"]["width"])


async def screenshot(session: ClientSession, page: int, path: Path) -> str | None:
    # the element was scrolled to the middle: the screen shows it in place
    try:
        await call_text(session, "take_screenshot", {"pageId": page, "filePath": str(path)})
    # a failed screenshot loses the picture, not the element's facts
    except RuntimeError:
        return None
    return path.name


async def locate(url: str, device: Device, out_dir: Path,
                 refs: list[ElementRef]) -> list[Section]:
    found: list[Section] = []
    async with asyncio.timeout(settings.load_limit_s):
        async with open_page(device, out_dir) as (session, page):
            await navigate(session, page, url)
            snapshot = await call_text(session, "take_snapshot", {"pageId": page})
            for ref in refs:
                facts = await element_facts(session, page, ref, snapshot)
                same = next((s for s in found if facts and s.facts
                             and same_element(s.facts, facts)), None)
                if same:
                    if ref.evidence_id not in same.evidence_ids:
                        same.evidence_ids.append(ref.evidence_id)
                    continue
                section = Section(id=f"section.{len(found) + 1}",
                                  evidence_ids=[ref.evidence_id], element=ref.label())
                if facts is None:
                    section.error = "not found on this load"
                else:
                    section.facts = facts
                    section.screenshot = await screenshot(session, page, out_dir / (
                        f"{section.id.replace('.', '-')}-{device}.png"))
                found.append(section)
    return found


async def name_sections(sections: list[Section], out_dir: Path) -> None:
    shown = [s for s in sections if s.facts]
    if not shown:
        return
    content = []
    for n, s in enumerate(shown, 1):
        content.append({"type": "text", "text": f"Element {n}: {s.element}\n{json.dumps(s.facts)}"})
        if s.screenshot:
            content.append(image_block(out_dir / s.screenshot))
    # a quick, cheap model: naming what a screenshot shows needs no deep reasoning
    model = get_model(settings.naming_model, settings.naming_effort).with_structured_output(
        SectionNames, method="json_schema")
    names = await model.ainvoke([SystemMessage(NAME_SYSTEM), HumanMessage(content)])
    for name in names.sections:
        if 1 <= name.n <= len(shown):
            shown[name.n - 1].section = name.section


async def find_sections(url: str, device: Device, run_dir: Path,
                        refs: list[ElementRef]) -> list[Section]:
    out_dir = (run_dir / "loads").resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    sections = await locate(url, device, out_dir, refs)
    await name_sections(sections, out_dir)
    for section in sections:
        append_jsonl(run_dir, f"sections-{device}.jsonl", section)
    return sections


def section_item(section: Section) -> EvidenceItem:
    return EvidenceItem(id=section.id, source="section", kind="section",
                        data=section.model_dump(exclude={"id", "screenshot"}))
