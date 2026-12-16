from pathlib import Path
from typing import Literal

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field

from wpi.config import settings
from wpi.llm import get_model, image_block

JUDGE_SYSTEM = """You compare two screenshots of the same page. The first is the page \
unchanged; the second is the same page with one change, such as a script blocked. Decide \
whether the change broke the page.
- broke: the page is blank or mostly empty, its main content or layout is gone, or it shows an \
error.
- intact: the main content and layout are there. A missing ad, chat button, cookie banner or \
widget, or a different picture in a rotating banner, does not make the page broken."""
CLICKED = """
Both screenshots were taken right after the same click on {control}, so what it opened shows \
on both while the control works: the same on both is intact. Only if what the click opened on \
the first is missing on the second does the control no longer work: that is broke."""


class PageCheck(BaseModel):
    page: Literal["intact", "broke"]
    changed: str = Field(
        description="What is missing or different on the second screenshot, one sentence; "
                    "empty if nothing")


async def judge_page(reference: Path, test: Path, clicked: str | None = None) -> PageCheck:
    # a quick, cheap model: one look per test
    model = get_model(settings.naming_model, settings.naming_effort).with_structured_output(
        PageCheck, method="json_schema")
    # a block can make a click fast by breaking the control: the click screenshots show that
    system = JUDGE_SYSTEM + (CLICKED.format(control=clicked) if clicked else "")
    return await model.ainvoke([SystemMessage(system), HumanMessage([
        {"type": "text", "text": "Unchanged page:"}, image_block(reference),
        {"type": "text", "text": "With the change:"}, image_block(test),
    ])])
