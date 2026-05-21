from __future__ import annotations
from datetime import datetime
from rich.text import Text
from textual.widgets import Static, ProgressBar, DataTable, Label
from textual.containers import Vertical, Horizontal
from textual.reactive import reactive
from textual.widget import Widget
from typing import Optional

from ..models import Task, LogEntry, TaskStatus


class TaskProgressBar(Widget):
    DEFAULT_CSS = """
    TaskProgressBar {
        height: 3;
        padding: 0 1;
    }
    TaskProgressBar .task-header {
        height: 1;
        content-align: left middle;
    }
    TaskProgressBar .task-info {
        height: 1;
        content-align: right middle;
    }
    """

    task = reactive(None)

    def __init__(self, task: Optional[Task] = None, **kwargs):
        super().__init__(**kwargs)
        self.task = task

    def compose(self):
        with Horizontal():
            yield Label(self._get_task_label(), id="task-label", classes="task-header")
            yield Label(self._get_task_info(), id="task-info", classes="task-info")
        yield ProgressBar(total=100, show_eta=False, id="task-progress")

    def watch_task(self, old_task: Optional[Task], new_task: Optional[Task]):
        if new_task is None:
            return
        label = self.query_one("#task-label", Label)
        info = self.query_one("#task-info", Label)
        progress = self.query_one("#task-progress", ProgressBar)

        label.update(self._get_task_label())
        info.update(self._get_task_info())
        progress.update(progress=new_task.progress)

    def _get_task_label(self) -> Text:
        if self.task is None:
            return Text("No task")

        status_colors = {
            TaskStatus.PENDING: "dim",
            TaskStatus.RUNNING: "cyan",
            TaskStatus.SUCCESS: "green",
            TaskStatus.FAILED: "red",
            TaskStatus.WAITING_CAPTCHA: "yellow",
            TaskStatus.PAUSED: "magenta",
        }

        color = status_colors.get(self.task.status, "white")
        status_icon = {
            TaskStatus.PENDING: "⏸",
            TaskStatus.RUNNING: "▶",
            TaskStatus.SUCCESS: "✓",
            TaskStatus.FAILED: "✗",
            TaskStatus.WAITING_CAPTCHA: "🔐",
            TaskStatus.PAUSED: "⏸",
        }.get(self.task.status, "•")

        text = Text()
        text.append(f"{status_icon} ", style=color)
        text.append(f"{self.task.name}", style="bold white")
        if self.task.account:
            text.append(f" [{self.task.account}]", style="dim")
        return text

    def _get_task_info(self) -> Text:
        if self.task is None:
            return Text("")

        text = Text()
        if self.task.total > 0:
            text.append(f"{self.task.current}/{self.task.total} ", style="cyan")
        text.append(f"{self.task.progress:.1f}%", style="bold")
        if self.task.message:
            text.append(f" | {self.task.message}", style="dim")
        return text


class LogViewer(Widget):
    DEFAULT_CSS = """
    LogViewer {
        height: 100%;
    }
    LogViewer DataTable {
        height: 100%;
        scrollbar-gutter: stable;
    }
    """

    def __init__(self, max_lines: int = 500, **kwargs):
        super().__init__(**kwargs)
        self.max_lines = max_lines
        self._logs: list[LogEntry] = []

    def compose(self):
        table = DataTable(cursor_type="row", zebra_stripes=True, id="log-table")
        table.add_column("时间", width=20)
        table.add_column("级别", width=8)
        table.add_column("任务", width=15)
        table.add_column("账号", width=12)
        table.add_column("消息")
        yield table

    def add_log(self, entry: LogEntry):
        self._logs.append(entry)
        if len(self._logs) > self.max_lines:
            self._logs.pop(0)

        table = self.query_one("#log-table", DataTable)
        level_style = {
            "DEBUG": "dim",
            "INFO": "white",
            "WARNING": "yellow",
            "ERROR": "red",
            "SUCCESS": "green",
        }.get(entry.level, "white")

        level_text = Text(entry.level, style=level_style)
        time_str = entry.timestamp.strftime("%H:%M:%S.%f")[:-3]

        message_text = self._format_log_message(entry.message)
        task_id_text = entry.task_id or "-"
        account_text = entry.account or "-"

        row_styles = None
        special_indicators = ["🖱️", "⏳", "📜", "⌨️", "💰", "价格微调", "鼠标", "等待", "滚动", "按键"]
        if any(indicator in entry.message for indicator in special_indicators):
            row_styles = {"message": "bright_yellow"}

        table.add_row(
            time_str,
            level_text,
            task_id_text,
            account_text,
            message_text,
        )

        if row_styles:
            last_row_index = table.row_count - 1
            table.styles_rows[last_row_index] = row_styles

        if table.row_count > self.max_lines:
            table.remove_row(table.rows[0])

        table.scroll_end(animate=False)

    def _format_log_message(self, message: str) -> Text:
        """格式化日志消息，特殊事件使用明黄色高亮"""
        special_prefixes = {
            "🖱️": "bright_yellow",
            "⏳": "bright_yellow",
            "📜": "bright_yellow",
            "⌨️": "bright_yellow",
            "💰": "bright_yellow",
        }

        for prefix, color in special_prefixes.items():
            if message.startswith(prefix):
                return Text(message, style=color)

        if "价格微调" in message:
            return Text(message, style="bright_yellow")

        if any(indicator in message for indicator in ["鼠标", "等待", "滚动", "按键", "混淆"]):
            return Text(message, style="bright_yellow")

        return Text(message)

    def clear(self):
        self._logs.clear()
        table = self.query_one("#log-table", DataTable)
        table.clear()


class Dashboard(Widget):
    DEFAULT_CSS = """
    Dashboard {
        height: 100%;
    }
    Dashboard .stats {
        height: 3;
        dock: top;
        padding: 0 1;
    }
    Dashboard .tasks {
        height: 1fr;
        padding: 1;
        overflow-y: auto;
    }
    Dashboard .stat-item {
        width: 20;
        height: 100%;
        content-align: center middle;
    }
    """

    stats = reactive({
        "total": 0,
        "running": 0,
        "success": 0,
        "failed": 0,
        "pending": 0,
    })

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._tasks: dict[str, TaskProgressBar] = {}

    def compose(self):
        with Horizontal(classes="stats"):
            yield Static("总任务: [bold cyan]0[/]", id="stat-total", classes="stat-item")
            yield Static("运行中: [bold yellow]0[/]", id="stat-running", classes="stat-item")
            yield Static("成功: [bold green]0[/]", id="stat-success", classes="stat-item")
            yield Static("失败: [bold red]0[/]", id="stat-failed", classes="stat-item")
            yield Static("等待中: [bold dim]0[/]", id="stat-pending", classes="stat-item")
        yield Vertical(id="task-list", classes="tasks")

    def update_task(self, task: Task):
        task_list = self.query_one("#task-list", Vertical)

        if task.id not in self._tasks:
            progress_bar = TaskProgressBar(task=task, id=f"task-{task.id}")
            self._tasks[task.id] = progress_bar
            task_list.mount(progress_bar)
        else:
            self._tasks[task.id].task = task

        self._update_stats()

    def _update_stats(self):
        stats = {"total": 0, "running": 0, "success": 0, "failed": 0, "pending": 0}
        for pb in self._tasks.values():
            if pb.task is None:
                continue
            stats["total"] += 1
            status = pb.task.status
            if status == TaskStatus.RUNNING:
                stats["running"] += 1
            elif status == TaskStatus.SUCCESS:
                stats["success"] += 1
            elif status == TaskStatus.FAILED:
                stats["failed"] += 1
            elif status == TaskStatus.PENDING:
                stats["pending"] += 1

        self.stats = stats

        self.query_one("#stat-total", Static).update(f"总任务: [bold cyan]{stats['total']}[/]")
        self.query_one("#stat-running", Static).update(f"运行中: [bold yellow]{stats['running']}[/]")
        self.query_one("#stat-success", Static).update(f"成功: [bold green]{stats['success']}[/]")
        self.query_one("#stat-failed", Static).update(f"失败: [bold red]{stats['failed']}[/]")
        self.query_one("#stat-pending", Static).update(f"等待中: [bold dim]{stats['pending']}[/]")

    def clear_tasks(self):
        task_list = self.query_one("#task-list", Vertical)
        task_list.remove_children()
        self._tasks.clear()
        self._update_stats()
