"""Readable market notes and their linked headlines."""

from datetime import datetime

from rich.console import Group
from rich.constrain import Constrain
from rich.text import Text
from textual.containers import VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Footer, OptionList, Static

from .news_ui import open_story


def note_body(result, previous_at, headings=()):
    conclusion = headings[0] if headings else "结论"
    sections = [Text.assemble((conclusion + "\n", "bold #97aabd"), (result["judgment"], "bold #e6eef4"))]
    if result["comparison"] and previous_at is not None:
        stamp = datetime.fromtimestamp(previous_at).strftime("%m-%d %H:%M")
        sections.append(Text.assemble((f"较上次 · {stamp}\n", "bold #97aabd"), result["comparison"]))
    for index, line in enumerate(result["paragraphs"]):
        heading = headings[index + 1] if headings else "依据与推演" if index == 0 else ""
        prefix = heading + "\n" if heading else ""
        sections.append(Text.assemble((prefix, "bold #97aabd"), (line, "#dce8ee")))
    if result["watch"]:
        watch = Text((headings[-1] if headings else "接下来关注") + "\n", "bold #97aabd")
        watch.append("\n".join("• " + line for line in result["watch"]), "#dce8ee")
        sections.append(watch)
    if result["limitations"]:
        sections.append(Text("数据局限  " + result["limitations"], "#97aabd"))
    return Constrain(Group(*[item for i, section in enumerate(sections)
                             for item in ((Text(""), section) if i else (section,))]), 120)


class AnalysisPanel(Static):
    def on_click(self, event):
        offset = event.get_content_offset(self)
        if event.button == 1 and offset is not None and offset.y == 0:
            self.app.action_analysis_details()


class AnalysisScreen(ModalScreen):
    BINDINGS = [("escape", "dismiss", "返回")]
    DEFAULT_CSS = """
    AnalysisScreen VerticalScroll { padding: 1 2; }
    AnalysisScreen OptionList { height: auto; max-width: 104; }
    """

    def __init__(self, coin, entry, *, headings=()):
        super().__init__()
        self.coin, self.entry = coin, entry
        self.headings = headings

    def compose(self):
        captured_at, result, _, previous_at, stories = self.entry
        stamp = datetime.fromtimestamp(captured_at).strftime("%m-%d %H:%M")
        with VerticalScroll():
            yield Static(Text(f"{self.coin} AI分析 · {stamp}", "bold #79d9df"))
            yield Static("")
            yield Static(note_body(result, previous_at, self.headings))
            if stories:
                yield Static(Text("\n相关消息", "bold #79d9df"))
                yield OptionList(*(Text(f"{story.headline.display_time()}  {story.source}  {story.headline.title}")
                                   for story in stories))
        yield Footer()

    def on_option_list_option_selected(self, event):
        open_story(self.app, self.entry[4][event.option_index])
