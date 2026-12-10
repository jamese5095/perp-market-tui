"""Clickable headlines, watchlist news, and original reports."""

from datetime import datetime

from rich.console import Group
from rich.table import Table
from rich.text import Text
from textual import events
from textual.containers import VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Footer, OptionList, Static
from textual.widgets.option_list import Option

from .news import combine_news


def open_story(app, story):
    if len(story.reports) == 1:
        app.open_url(story.url)
    else:
        app.push_screen(ReportsScreen(story))


class ReportsScreen(ModalScreen):
    BINDINGS = [("escape", "dismiss", "返回")]
    DEFAULT_CSS = """
    ReportsScreen { align: center middle; background: #000000 65%; }
    ReportsScreen OptionList { width: 85%; max-width: 110; height: auto; max-height: 75%; }
    """

    def __init__(self, story):
        super().__init__()
        self.story = story

    def compose(self):
        yield OptionList(*(
            Option(Text.assemble(
                (report.source + "  ", "#79d9df"), report.title,
                ("  " + report.display_time(), "#97aabd"),
            ))
            for report in self.story.reports
        ))

    def on_option_list_option_selected(self, event):
        self.app.open_url(self.story.reports[event.option_index].url)


class NewsPanel(Static):
    entries = ()
    home = False

    expanded_blocks = ()
    hovered = None

    def show_news(
        self, coin, result, selected=None, limit=3, *, home=False,
        pending=False, expanded=False,
    ):
        self.home = home
        title = Text(no_wrap=True, overflow="ellipsis")
        title.append(f"{coin} 新闻", "bold #79d9df")
        if home:
            title.append("  [A 全部自选]", "bold #79d9df")
        entries = result.items[:limit] if result else []
        self.expanded_blocks = ()
        if expanded:
            self.expanded_blocks = self.layout_expanded(entries)
        self.entries = entries
        if result is None or pending:
            title.append("  ·  正在加载", "#97aabd")
        if result is not None:
            title.append(f"  ·  {len(self.entries)}/{len(result.items)} 条", "#97aabd")
            if result.unavailable:
                title.append("  ·  部分来源未更新", "#efbd72")
            elif not self.entries and not pending:
                title.append("  ·  近 7 日暂无相关更新", "#97aabd")
        if self.expanded_blocks:
            self.expanded_title = title
            self.render_expanded()
            return
        self.hovered = None
        wide = not home and self.app.size.width >= 100
        all_assets = coin == "全部自选"
        rows = Table.grid(expand=wide, padding=(0, 1) if wide else 0)
        if wide:
            rows.add_column(ratio=1, no_wrap=True, overflow="ellipsis")
            rows.add_column(width=19, no_wrap=True, overflow="ellipsis")
            rows.add_column(width=11, no_wrap=True)
            if all_assets:
                rows.add_column(width=15, no_wrap=True, overflow="ellipsis")
        else:
            rows.add_column(no_wrap=True, overflow="ellipsis")
        for i, story in enumerate(self.entries):
            report = story.headline
            marker = "▸ " if i == selected else "  " if selected is not None else ""
            headline = Text.assemble((marker, "#79d9df"), report.title)
            if wide:
                cells = [
                    headline,
                    Text(story.source, "#79d9df"),
                    Text(report.display_time(), "#97aabd"),
                ]
                if all_assets:
                    cells.append(Text(" ".join(story.assets), "#97aabd"))
                rows.add_row(*cells)
            else:
                compact = Text.assemble(
                    (marker + report.display_time() + "  ", "#97aabd"),
                    ((" ".join(story.assets) + "  ") if all_assets else "", "#97aabd"),
                    (story.source + "  ", "#79d9df"),
                    report.title,
                )
                rows.add_row(compact)
        self.update(Group(title, rows) if self.entries else title)

    def layout_expanded(self, entries):
        width = min(100, self.content_size.width or self.app.size.width - 8)
        width = max(1, width)
        blocks = []
        today = datetime.now().date()
        for story in entries:
            report = story.headline
            headline = Text(" ".join(report.title.split()), style="#e6eef4")
            wrapped = headline.wrap(self.app.console, width, overflow="fold")
            lines = list(wrapped[:2])
            if not lines:
                lines = [Text()]
            if len(wrapped) > 2:
                lines[-1].truncate(width - 1)
                lines[-1].append("…")
            for line in lines:
                line.no_wrap = True
                line.overflow = "ellipsis"
            date = datetime.fromtimestamp(report.timestamp)
            stamp = report.date_only or date.strftime("%H:%M" if date.date() == today else "%m-%d %H:%M")
            meta = Text(f"{stamp}  ·  {story.source}", style="#97aabd", no_wrap=True, overflow="ellipsis")
            meta.truncate(width, overflow="ellipsis")
            blocks.append((*lines, meta))
        return tuple(blocks)

    def render_expanded(self):
        rows = []
        width = min(100, self.content_size.width or self.app.size.width - 8)
        for i, block in enumerate(self.expanded_blocks):
            if i:
                rows.append(Text(""))
            active = self.entries[i].url == self.hovered
            for line in block:
                if active:
                    line = line.copy()
                    line.pad_right(max(0, width - line.cell_len))
                    line.stylize("on #233746")
                rows.append(line)
        self.update(Group(self.expanded_title, *rows))

    def story_at(self, row):
        if row < 1:
            return None
        if not self.expanded_blocks:
            return self.entries[row - 1] if row <= len(self.entries) else None
        for story, block in zip(self.entries, self.expanded_blocks):
            if 1 <= row <= len(block):
                return story
            row -= len(block) + 1
        return None

    def on_mouse_move(self, event: events.MouseMove):
        if not self.expanded_blocks:
            return
        offset = event.get_content_offset(self)
        story = self.story_at(offset.y) if offset is not None else None
        hovered = story.url if story else None
        if hovered != self.hovered:
            self.hovered = hovered
            self.render_expanded()

    def on_leave(self, event: events.Leave):
        if self.expanded_blocks and self.hovered is not None:
            self.hovered = None
            self.render_expanded()

    def on_click(self, event: events.Click):
        offset = event.get_content_offset(self)
        if event.button != 1 or offset is None:
            return
        if offset.y == 0 and self.home:
            self.app.action_all_news()
        elif story := self.story_at(offset.y):
            open_story(self.app, story)


class NewsScreen(ModalScreen):
    BINDINGS = [
        ("up", "move(-1)", "上一条"),
        ("down", "move(1)", "下一条"),
        ("enter", "open_article", "查看来源"),
        ("escape", "dismiss", "返回"),
    ]
    DEFAULT_CSS = """
    NewsScreen VerticalScroll { padding: 1 2; }
    NewsScreen NewsPanel { height: auto; }
    """

    def __init__(self, coin=None):
        super().__init__()
        self.coin = coin
        self.selected = 0

    def compose(self):
        with VerticalScroll(can_focus=False):
            yield NewsPanel()
        yield Footer()

    def on_mount(self):
        self.update_news()

    def update_news(self):
        panel = self.query_one(NewsPanel)
        limit = 20
        pending = False
        if self.coin is None:
            available = {
                coin: self.app.news_results[coin]
                for coin in self.app.symbols if coin in self.app.news_results
            }
            result = combine_news(available)
            pending = len(available) < len(self.app.symbols)
            limit = 100
        else:
            result = self.app.news_results.get(self.coin)
        self.selected = min(self.selected, max(0, min(limit, len(result.items)) - 1)) if result else 0
        panel.show_news(
            self.coin or "全部自选", result, self.selected, limit=limit, pending=pending,
        )

    def action_move(self, step):
        panel = self.query_one(NewsPanel)
        if panel.entries:
            self.selected = (self.selected + step) % len(panel.entries)
            self.update_news()
            scroll = self.query_one(VerticalScroll)
            if not scroll.scroll_y <= self.selected + 1 < scroll.scroll_y + scroll.size.height:
                scroll.scroll_to(y=self.selected, animate=False)

    def action_open_article(self):
        entries = self.query_one(NewsPanel).entries
        if entries:
            open_story(self.app, entries[self.selected])
