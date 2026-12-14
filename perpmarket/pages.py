"""Persistent main pages and shared navigation for the market terminal."""
from datetime import datetime
import time

from rich.console import Group
from rich.text import Text
from textual import work
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import Screen, ModalScreen
from textual.widgets import Button, Footer, Static, OptionList
from textual.widgets.option_list import Option

from .news import combine_news
from .news_ui import NewsPanel, news_heading, open_story, story_title
from .research_ui import btc_context
from .structure import stamp, fmt


PAGES = ("自选市场", "标的研究", "事件叙事", "交易复盘")
VIEWS = ("概览", "资金与仓位", "波动与预期")
FOCUS = (
    "概括市场结构与消息的主要矛盾，给出验证和反证。",
    "优先解释主动成交、持仓、盘口与清算，说明谁可能承压、谁可能被迫交易及替代解释。",
    "聚焦 IV、RV、期限结构及偏斜的变化，检查风险定价与价格及新闻是否背离。",
)
ACCENT = "bold #79d9df"
MUTED = "#97aabd"


class Control(Button, can_focus=False):
    DEFAULT_CSS = """
    Control { width: auto; min-width: 0; height: 1; padding: 0 1; border: none; }
    Control.chosen { text-style: bold underline; color: #79d9df; background: #233746; }
    """

    def __init__(self, label, id):
        super().__init__(label, id=id, compact=True)


class Navigation(Horizontal):
    DEFAULT_CSS = """
    Navigation { height: 3; padding: 1 1 0 1; border-bottom: solid #385268; background: #15232e; }
    Navigation #brand { width: 11; height: 1; text-style: bold; color: #79d9df; }
    Navigation #nav-info { width: 1fr; height: 1; text-align: right; color: #97aabd; }
    """

    def compose(self):
        yield Static(" MARKET", id="brand")
        for n, title in enumerate(PAGES,1):
            yield Control(f"{n} {title}", f"page-{n}")
        yield Static(id="nav-info")
        yield Control("? 帮助", "help-page")

    def on_resize(self):
        width = self.size.width
        self.query_one("#brand").display = width >= 78
        self.query_one("#help-page").display = width >= 67
        for n,title in enumerate(PAGES,1):
            btn = self.query_one(f"#page-{n}", Control)
            btn.label = ("▸" if n == self.screen.number else "") + f"{n} {title if width >= 60 else title[-2:]}"
            btn.set_class(n == self.screen.number, "chosen")
        self.refresh_info()

    def refresh_info(self):
        self.query_one("#nav-info", Static).update(Text(
            f"{self.app.coin}   {datetime.now():%m-%d  %H:%M:%S}  " if self.size.width >= 104 else "",
            no_wrap=True), layout=False)

    def on_button_pressed(self, event):
        event.stop()
        if event.button.id == "help-page":
            self.app.action_guide()
        else:
            self.app.action_page(int(event.button.id[-1]))


class MainPage(Screen):
    AUTO_FOCUS = ""
    BINDINGS = [
        *(Binding(str(i), f"app.page({i})", show=False) for i in range(1,5)),
        ("slash", "app.search", "标的"), ("k", "app.chart", "K线"),
        ("question_mark", "app.guide", "帮助"), ("p", "app.toggle_plain", "黑白"),
        Binding("a", "app.all_news", show=False), Binding("b", "app.background", show=False),
    ]

    def on_screen_resume(self):
        self.call_after_refresh(self.app.refresh_panel)


class Reading(ModalScreen):
    BINDINGS = [("escape", "dismiss", "返回")]
    DEFAULT_CSS = """
    Reading { align: center middle; background: #000000 55%; }
    Reading VerticalScroll { width: 92%; max-width: 112; height: 85%; padding: 1 2; background: #15232e; border: solid #385268; }
    Reading Static { height: auto; }
    """

    def __init__(self, body):
        super().__init__()
        self.body = body

    def compose(self):
        with VerticalScroll():
            yield Static(self.body)
        yield Footer()


class Timeline(NewsPanel):
    def on_click(self, event):
        event.prevent_default()
        offset = event.get_content_offset(self)
        if offset and event.button == 1 and (story := self.story_at(offset.y)):
            self.screen.choose(self.entries.index(story))
            if event.chain == 2:
                open_story(self.app, story)


class EventsPage(MainPage):
    number = 3
    BINDINGS = [
        ("up", "move(-1)", "上一条"), ("down", "move(1)", "下一条"),
        ("enter", "article", "原文"), ("a", "app.all_news", "全部"),
        ("n", "app.news", "当前标的"), ("u", "app.refresh_news", "刷新新闻"),
        ("b", "macro", "宏观"), ("escape", "app.page(1)", "自选"),
    ]
    DEFAULT_CSS = """
    EventsPage .tools { height: 2; padding: 0 1; margin-top: 1; }
    #event-layout { height: 1fr; padding: 0 1; }
    #event-layout > VerticalScroll { padding: 0 2; border-top: solid #385268; }
    #event-layout Static, #macro-body { height: auto; }
    #event-feed { width: 30fr; background: #15232e; }
    #event-detail { width: 42fr; }
    #event-context { width: 28fr; background: #15232e; }
    #event-layout.middle #event-feed { width: 42fr; }
    #event-layout.middle #event-context { display: none; }
    #event-layout.narrow { layout: vertical; }
    #event-layout.narrow #event-feed, #event-layout.narrow #event-detail { width: 1fr; height: 1fr; }
    #event-source { margin-top: 1; }
    #macro { padding: 1 3; }
    """
    coin = None
    macro = False
    selection = None
    selected = 0

    def compose(self):
        yield Navigation()
        with Horizontal(classes="tools"):
            yield Control("全部", "all-events")
            for name in self.app.symbols:
                yield Control(name, "filter-"+name)
            yield Control("B 宏观日历", "macro-button")
            yield Control("U 刷新", "refresh-events")
        with Horizontal(id="event-layout"):
            with VerticalScroll(id="event-feed", can_focus=False):
                yield Static(id="event-title")
                yield Timeline()
            with VerticalScroll(id="event-detail", can_focus=False):
                yield Static(id="report-body")
                yield Control("Enter 查看原文", "event-source")
            with VerticalScroll(id="event-context", can_focus=False):
                yield Static(id="related")
        with VerticalScroll(id="macro"):
            yield Static("读取 BTC 背景与美联储日程…", markup=False, id="macro-body")
        yield Footer()

    def on_resize(self):
        if self.query("#event-layout"):
            self.query_one("#event-layout").set_class(self.size.width < 145, "middle")
            self.query_one("#event-layout").set_class(self.size.width < 90, "narrow")
            self.call_after_refresh(self.update_news)

    def on_screen_resume(self):
        self.call_after_refresh(self.update_news)

    def update_news(self):
        if not self.is_mounted or not self.query(Timeline):
            return
        self.query_one("#macro").display = self.macro
        self.query_one("#event-layout").display = not self.macro
        for btn in self.query(".tools Control"):
            btn.set_class(btn.id == ("macro-button" if self.macro else "filter-"+self.coin if self.coin else "all-events"), "chosen")
            if btn.id.startswith("filter-") and self.size.width < 106:
                btn.display = btn.id=="filter-"+self.app.coin
            else:
                btn.display = True
        if self.macro:
            return
        available = {k:v for k,v in self.app.news_results.items() if k in self.app.symbols}
        result = available.get(self.coin) if self.coin else combine_news(available)
        title = news_heading(self.coin or "全部自选", result, pending=not self.coin and len(available)<len(self.app.symbols),
                             notice=self.app.news_refresh_notice)
        self.query_one("#event-title",Static).update(title)
        panel = self.query_one(Timeline)
        panel.show_news(self.coin or "全部自选", result, expanded=True, home=True,
                        metadata_first=True, show_header=False, scroll=self.query_one("#event-feed"))
        if getattr(self,"last_scope",False) != self.coin:
            self.last_scope = self.coin
            for selector in ("#event-feed","#event-detail","#event-context"):
                self.query_one(selector).scroll_home(animate=False)
        self.selected = next((i for i,s in enumerate(panel.entries) if s.url==self.selection),0)
        self.render_story()

    def choose(self, index):
        self.selected = index
        self.render_story()
        panel = self.query_one(Timeline)
        scroll = self.query_one("#event-feed")
        y = panel.story_rows()[self.selection]+1
        if not scroll.scroll_y <= y < scroll.scroll_y+scroll.content_size.height-3:
            scroll.scroll_to(y=max(0,y-1),animate=False)
        self.query_one("#event-detail").scroll_home(animate=False)

    def render_story(self):
        panel = self.query_one(Timeline)
        story = panel.entries[self.selected] if panel.entries else None
        self.selection = story.url if story else None
        panel.selected_story = story
        if panel.expanded_blocks:
            panel.render_expanded()
        self.query_one("#event-source").display = bool(story)
        lines = [Text("事件详情", ACCENT),Text("")]
        if story:
            lines.extend([story_title(story), Text(""),
                          Text(f"{story.headline.display_time()}   {' / '.join(story.assets)}", MUTED),
                          Text(""),Text(f"同事件报道   {story.source_count} 家", ACCENT)])
            for r in story.reports:
                lines.extend([Text(""),Text(f"{r.source}   {r.display_time()}", MUTED),Text(r.title)])
        else:
            lines.append(Text("当前筛选暂无报道", MUTED))
        self.query_one("#report-body",Static).update(Group(*lines))
        self.refresh_related()

    def refresh_related(self):
        if self.macro or not self.query(Timeline):
            return
        panel = self.query_one(Timeline)
        if self.selected >= len(panel.entries):
            self.query_one("#related", Static).update("")
            return
        story = panel.entries[self.selected]
        lines = [Text("相关标的   ·   当前行情", ACCENT), Text("与消息发布时间不同", MUTED)]
        for coin in story.assets or (self.app.coin,):
            mark, day, _, hour, oi, *_ = self.app.current_watchlist_metrics(coin, time.time())
            lines.extend([Text(""),Text(f"{coin}    "+(f"{mark:,.4f}" if mark else "—"), "bold"),
                          Text(f"1h  {fmt(hour)}    24h  {fmt(day)}"),Text(f"OI 1h  {fmt(oi)}")])
        self.query_one("#related",Static).update(Group(*lines))

    def action_move(self, step):
        entries = self.query_one(Timeline).entries
        if entries and not self.macro:
            self.choose((self.selected+step)%len(entries))

    def action_article(self):
        entries = self.query_one(Timeline).entries
        if entries and not self.macro:
            open_story(self.app, entries[self.selected])

    def action_macro(self):
        self.macro = not self.macro
        self.app.event_scope = "macro" if self.macro else "current" if self.coin else "all"
        self.update_news()
        if self.macro:
            self.load_macro()

    @work(exclusive=True)
    async def load_macro(self):
        try:
            content = await btc_context()
        except (ValueError, KeyError, TypeError, IndexError, OSError, AttributeError):
            content = "宏观资料暂不可用，按 B 切回新闻后可重试。"
        self.query_one("#macro-body", Static).update(content)

    def on_button_pressed(self,event):
        key = event.button.id
        if key.startswith("filter-"):
            if key[7:] != self.app.coin:
                self.app.select_symbol(key[7:])
            else:
                self.app.action_news()
        elif key == "macro-button":
            self.action_macro()
        elif key == "refresh-events":
            self.app.action_refresh_news()
        elif key == "event-source":
            self.action_article()
        elif key == "all-events":
            self.app.action_all_news()


class ReviewPage(MainPage):
    number = 4
    BINDINGS = [
        ("j","app.journal","记录判断"), ("r","app.replay","历史回放"),
        ("escape","app.page(1)","自选"),
    ]
    DEFAULT_CSS = """
    .tools { height: 2; padding: 0 1; margin-top: 1; }
    #review-layout { height: 1fr; padding: 0 1; }
    #review-layout.narrow { layout: vertical; }
    #review-detail { padding: 0 2; border-top: solid #385268; }
    #review-text { height: auto; }
    #review-list { width: 34fr; background: #15232e; border: none; }
    #review-detail { width: 66fr; }
    #review-layout.narrow #review-list, #review-layout.narrow #review-detail { width: 1fr; height: 1fr; }
    """
    def compose(self):
        yield Navigation()
        with Horizontal(classes="tools"):
            yield Control("J 记录判断", "journal-button")
            yield Control("R 历史回放", "replay-button")
        with Horizontal(id="review-layout"):
            yield OptionList(id="review-list")
            with VerticalScroll(id="review-detail",can_focus=False):
                yield Static(id="review-text")
        yield Footer()

    def on_resize(self):
        if self.query("#review-layout"):
            self.query_one("#review-layout").set_class(self.size.width < 90, "narrow")

    def on_screen_resume(self):
        self.call_after_refresh(self.reload)

    def reload(self):
        self.rows = list(self.app.db.execute(
            "select j.*,p.direction,p.entry,p.mae,p.mfe,p.venue from journal j "
            "left join journal_path p using(id) where coin=? order by id desc", (self.app.coin,)))
        choices = self.query_one(OptionList)
        previous = choices.highlighted or 0
        choices.clear_options()
        choices.add_options(Option(Text(f"#{r['id']}  {stamp(r['ts'])}   {r['thesis'][:30]}")) for r in self.rows)
        if self.rows:
            choices.highlighted = min(previous,len(self.rows)-1)
            choices.focus()
        self.draw_record()

    def on_option_list_option_highlighted(self):
        self.draw_record()

    def draw_record(self):
        title = Text(f"{self.app.coin}   ·   交易判断    {len(self.rows)} 条", ACCENT)
        body = [title, Text("")]
        index = self.query_one(OptionList).highlighted
        if index is None or not self.rows or index>=len(self.rows):
            body.append(Text("暂无记录。按 J 写下判断、失效条件和风险预算，按 R 查看历史回放。"))
        else:
            r = self.rows[index]
            for label,key in (("判断依据","thesis"),("失效条件","invalid"),("风险预算","budget"),("离场原因","exit_reason")):
                body.extend([Text(label, ACCENT),Text(r[key] or "—"),Text("")])
            if r["entry"]:
                body.append(Text(f"{r['venue']} · {r['direction']}  {r['entry']}   最大不利 {fmt(r['mae'])}   最大有利 {fmt(r['mfe'])}"))
        self.query_one("#review-text",Static).update(Group(*body))

    def on_button_pressed(self,event):
        if event.button.id == "journal-button":
            self.app.action_journal()
        elif event.button.id == "replay-button":
            self.app.action_replay()
