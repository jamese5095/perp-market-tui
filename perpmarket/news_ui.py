"""Clickable headlines, watchlist news, and original reports."""

from datetime import datetime

from rich.console import Group
from rich.table import Table
from rich.text import Text
from textual import events
from textual.screen import ModalScreen
from textual.widgets import OptionList, Static
from textual.widgets.option_list import Option



def open_story(app, story):
    if len(story.reports) == 1:
        app.open_url(story.url)
    else:
        app.push_screen(ReportsScreen(story))


def story_title(story):
    title = Text()
    if story.is_update:
        title.append("新进展  ", "bold #efbd72")
    title.append(" ".join(story.headline.title.split()))
    return title


def news_heading(coin, result, *, home=False, pending=False, notice=""):
    title = Text(f"{coin} 新闻", "bold #76d2dc", no_wrap=True, overflow="ellipsis")
    if home:
        title.append("  [A 全部自选]", "#95a5b5")
    if notice:
        title.append("  ·  " + notice, "#97aabd")
    elif result is None or pending:
        title.append("  ·  正在加载", "#97aabd")
    if result is not None:
        title.append(f"   {len(result.items)} 件", "#97aabd")
        if result.unavailable:
            title.append("  ·  部分来源未更新", "#efbd72")
        elif not result.items and not pending:
            title.append("  ·  近 7 日暂无相关更新", "#97aabd")
    return title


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
    metadata_first = False
    show_header = True
    new_while_scrolling = False

    def show_news(
        self, coin, result, selected=None, *, home=False,
        pending=False, expanded=False, metadata_first=False, notice="", show_header=True, scroll=None,
    ):
        view = (coin, selected, home, pending, expanded, metadata_first, notice,
                show_header, self.content_size.width, self.app.size.width)
        previous = getattr(self, "_view", None)
        same_feed = previous is not None and previous[0] == coin
        scroll_y = int(scroll.scroll_y) if scroll is not None and same_feed else 0
        if not scroll_y:
            self.new_while_scrolling = False
        if getattr(self, "_view", None) == view and getattr(self, "_result", None) is result:
            return
        anchor = self.story_at(scroll_y) or self.story_at(scroll_y + 1) if scroll_y else None
        previous_rows = self.story_rows() if anchor else {}
        self._view, self._result = view, result
        self.home = home
        self.metadata_first = metadata_first
        self.show_header = show_header
        title = news_heading(coin, result, home=home, pending=pending, notice=notice) if show_header else None
        entries = result.items if result else []
        self.expanded_blocks = ()
        if expanded:
            self.expanded_blocks = self.layout_expanded(entries)
        self.entries = entries
        if anchor and anchor.url in (current_rows := self.story_rows()):
            shift = current_rows[anchor.url] - previous_rows[anchor.url]
            if shift > 0:
                self.new_while_scrolling = True
            if shift:
                self.call_after_refresh(scroll.scroll_to, y=max(0, scroll_y + shift), animate=False, immediate=True)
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
            headline = Text.assemble((marker, "#79d9df"), story_title(story))
            media_count = f"{story.source_count} 家 · " if story.source_count > 1 else ""
            if wide:
                cells = [
                    headline,
                    Text(media_count + story.source, "#79d9df"),
                    Text(report.display_time(), "#97aabd"),
                ]
                if all_assets:
                    cells.append(Text(" ".join(story.assets), "#97aabd"))
                rows.add_row(*cells)
            else:
                compact = Text.assemble(
                    (marker + report.display_time() + "  ", "#97aabd"),
                    ((" ".join(story.assets) + "  ") if all_assets else "", "#97aabd"),
                    (media_count + story.source + "  ", "#79d9df"),
                    story_title(story),
                )
                rows.add_row(compact)
        self.update(Group(title, rows) if title is not None and self.entries else title or rows)

    def layout_expanded(self, entries):
        width = min(120, self.content_size.width or self.app.size.width - 8)
        width = max(1, width - 2)
        blocks = []
        today = datetime.now().date()
        for story in entries:
            report = story.headline
            headline = story_title(story)
            headline.style = "#e6eef4"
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
            media_count = f"{story.source_count} 家  ·  " if story.source_count > 1 else ""
            meta = Text(f"{stamp}  ·  {media_count}{story.source}", style="#97aabd", no_wrap=True, overflow="ellipsis")
            meta.truncate(width, overflow="ellipsis")
            blocks.append((meta, *lines) if self.metadata_first else (*lines, meta))
        return tuple(blocks)

    def render_expanded(self):
        rows = [self.expanded_title, Text("")] if self.show_header else [Text("")]
        width = min(120, self.content_size.width or self.app.size.width - 8)
        for i, block in enumerate(self.expanded_blocks):
            if i:
                rows.append(Text(""))
            active = self.entries[i] is self.hovered or self.entries[i] is getattr(self, "selected_story", None)
            for index, line in enumerate(block):
                prefix = ("▸ " if active else "· ") if index == int(self.metadata_first) else "  "
                line = Text.assemble((prefix, "#79d9df" if active else "#97aabd"), line)
                line.no_wrap = True
                line.overflow = "ellipsis"
                if active:
                    line.pad_right(max(0, width - line.cell_len))
                    line.stylize("on #233746")
                rows.append(line)
        self.update(Group(*rows))

    def story_rows(self):
        row = int(self.show_header) + bool(self.expanded_blocks)
        rows = {}
        for index, story in enumerate(self.entries):
            rows[story.url] = row
            row += len(self.expanded_blocks[index]) + 1 if self.expanded_blocks else 1
        return rows

    def story_at(self, row):
        if not self.expanded_blocks:
            index = row - int(self.show_header)
            return self.entries[index] if 0 <= index < len(self.entries) else None
        row -= int(self.show_header)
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
        if story is not self.hovered:
            self.hovered = story
            self.render_expanded()

    def on_leave(self, event: events.Leave):
        if self.expanded_blocks and self.hovered is not None:
            self.hovered = None
            self.render_expanded()

    def on_click(self, event: events.Click):
        offset = event.get_content_offset(self)
        if event.button != 1 or offset is None:
            return
        if offset.y == 0 and self.home and self.show_header:
            self.app.action_all_news()
        elif story := self.story_at(offset.y):
            open_story(self.app, story)
