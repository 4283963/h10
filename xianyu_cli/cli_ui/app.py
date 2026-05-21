from __future__ import annotations
import asyncio
import time
from datetime import datetime
from typing import Optional, Callable, Any
from dataclasses import dataclass, field
from textual.app import App, ComposeResult
from textual.widgets import Header, Footer, TabbedContent, TabPane, Static, Label
from textual.containers import Horizontal, Vertical
from textual.reactive import reactive
from loguru import logger

from ..models import Task, LogEntry, Notification, TaskStatus
from ..obfuscator import ObfuscationEvent
from ..price_manager import PriceAdjustEvent
from .widgets import Dashboard, LogViewer


@dataclass
class TaskHeartbeat:
    task_id: str
    last_update: float
    status: TaskStatus
    progress: float
    stale_threshold: float = 60.0

    def is_stale(self, current_time: float) -> bool:
        if self.status in (TaskStatus.SUCCESS, TaskStatus.FAILED):
            return False
        return (current_time - self.last_update) > self.stale_threshold


class TaskWatchdog:
    def __init__(self, on_stale_task: Callable[[Task], None]):
        self._heartbeats: dict[str, TaskHeartbeat] = {}
        self._on_stale_task = on_stale_task
        self._stopped = asyncio.Event()
        self._task: Optional[asyncio.Task] = None
        self._stale_tasks: set[str] = set()

    def start(self):
        self._task = asyncio.create_task(self._watch_loop())

    def stop(self):
        self._stopped.set()
        if self._task and not self._task.done():
            self._task.cancel()

    def record_heartbeat(self, task: Task):
        current_time = time.time()
        if task.id in self._heartbeats:
            hb = self._heartbeats[task.id]
            hb.last_update = current_time
            hb.status = task.status
            hb.progress = task.progress
        else:
            self._heartbeats[task.id] = TaskHeartbeat(
                task_id=task.id,
                last_update=current_time,
                status=task.status,
                progress=task.progress,
            )

        if task.id in self._stale_tasks and task.status in (TaskStatus.SUCCESS, TaskStatus.FAILED):
            self._stale_tasks.discard(task.id)

    async def _watch_loop(self):
        logger.info("Task Watchdog 已启动")
        check_interval = 5.0

        while not self._stopped.is_set():
            try:
                await asyncio.sleep(check_interval)
                await self._check_stale_tasks()
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Watchdog 检查异常: {e}")

        logger.info("Task Watchdog 已停止")

    async def _check_stale_tasks(self):
        current_time = time.time()
        stale_tasks = []

        for task_id, hb in list(self._heartbeats.items()):
            if hb.is_stale(current_time) and task_id not in self._stale_tasks:
                self._stale_tasks.add(task_id)
                stale_tasks.append(task_id)

                task = Task(
                    id=task_id,
                    name=f"[无响应] 任务 {task_id}",
                    status=TaskStatus.FAILED,
                    progress=hb.progress,
                    error="任务长时间无响应，已被 Watchdog 标记为失败",
                )

                logger.warning(f"Watchdog 检测到无响应任务: {task_id}, 无响应时间: {current_time - hb.last_update:.1f}s")

                try:
                    self._on_stale_task(task)
                except Exception as e:
                    logger.error(f"处理无响应任务失败: {e}")

    def get_health_report(self) -> dict:
        current_time = time.time()
        return {
            "total_tasks": len(self._heartbeats),
            "stale_tasks": len(self._stale_tasks),
            "active_tasks": sum(
                1 for hb in self._heartbeats.values()
                if hb.status not in (TaskStatus.SUCCESS, TaskStatus.FAILED)
            ),
        }


class AutomationApp(App):
    CSS_PATH = "app.tcss"

    BINDINGS = [
        ("q", "quit", "退出"),
        ("p", "toggle_pause", "暂停/继续"),
        ("r", "refresh", "刷新"),
        ("c", "clear_logs", "清除日志"),
        ("w", "watchdog_status", "Watchdog 状态"),
    ]

    is_paused = reactive(False)
    watchdog_status = reactive("运行中")

    def __init__(
        self,
        on_start: Optional[Callable[[], Any]] = None,
        on_pause: Optional[Callable[[bool], Any]] = None,
        on_stale_task: Optional[Callable[[Task], None]] = None,
        **kwargs,
    ):
        super().__init__(**kwargs)
        self._on_start = on_start
        self._on_pause = on_pause
        self._on_stale_task = on_stale_task
        self._dashboard: Optional[Dashboard] = None
        self._log_viewer: Optional[LogViewer] = None
        self._notification_queue: asyncio.Queue[Notification] = asyncio.Queue()
        self._watchdog: Optional[TaskWatchdog] = None
        self._watchdog_task: Optional[asyncio.Task] = None
        self._status_bar: Optional[Label] = None

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        yield Label("系统就绪", id="status-bar", classes="status-bar")
        with TabbedContent(initial="dashboard"):
            with TabPane("控制台", id="dashboard"):
                yield Dashboard(id="main-dashboard")
            with TabPane("日志", id="logs"):
                yield LogViewer(id="main-log-viewer")
            with TabPane("通知", id="notifications"):
                yield Vertical(id="notification-list")
        yield Footer()

    def on_mount(self):
        self._dashboard = self.query_one("#main-dashboard", Dashboard)
        self._log_viewer = self.query_one("#main-log-viewer", LogViewer)
        self._status_bar = self.query_one("#status-bar", Label)

        self._watchdog = TaskWatchdog(on_stale_task=self._handle_stale_task)
        self._watchdog.start()

        asyncio.create_task(self._watchdog_status_updater())

        if self._on_start:
            asyncio.create_task(self._safe_call(self._on_start))

        asyncio.create_task(self._notification_worker())
        asyncio.create_task(self._ui_keepalive())

        self.add_log(LogEntry(
            timestamp=datetime.now(),
            level="INFO",
            message="Watchdog 守护线程已启动，监控任务健康状态",
        ))

    def add_obfuscation_event(self, event: ObfuscationEvent):
        """添加混淆事件到日志"""
        try:
            self.add_log(LogEntry(
                timestamp=datetime.fromtimestamp(event.timestamp),
                level="INFO",
                message=event.to_log_message(),
                task_id="obfuscator",
            ))
        except Exception as e:
            logger.debug(f"添加混淆事件失败: {e}")

    def add_price_adjust_event(self, event: PriceAdjustEvent):
        """添加价格调整事件到日志"""
        try:
            self.add_log(LogEntry(
                timestamp=event.timestamp,
                level="INFO" if event.success else "ERROR",
                message=event.to_log_message(),
                task_id="price_manager",
                account=event.account,
            ))
        except Exception as e:
            logger.debug(f"添加价格调整事件失败: {e}")

    async def _ui_keepalive(self):
        while True:
            try:
                await asyncio.sleep(2.0)
                if self._status_bar:
                    health = self._watchdog.get_health_report() if self._watchdog else {}
                    status_parts = [
                        f"任务: {health.get('total_tasks', 0)}",
                        f"活跃: {health.get('active_tasks', 0)}",
                        f"无响应: {health.get('stale_tasks', 0)}",
                    ]
                    self._status_bar.update(" | ".join(status_parts))
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.debug(f"UI 保活线程异常: {e}")

    async def _watchdog_status_updater(self):
        while True:
            try:
                await asyncio.sleep(10.0)
                if self._watchdog:
                    health = self._watchdog.get_health_report()
                    if health.get("stale_tasks", 0) > 0:
                        self.watchdog_status = f"警告: {health['stale_tasks']} 个任务无响应"
                        self.add_log(LogEntry(
                            timestamp=datetime.now(),
                            level="WARNING",
                            message=f"Watchdog 检测到 {health['stale_tasks']} 个无响应任务",
                        ))
                    else:
                        self.watchdog_status = "运行中"
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.debug(f"Watchdog 状态更新异常: {e}")

    def _handle_stale_task(self, task: Task):
        self.add_log(LogEntry(
            timestamp=datetime.now(),
            level="ERROR",
            message=f"任务超时无响应: {task.name} - {task.error}",
            task_id=task.id,
        ))

        notification = Notification(
            type="warning",
            title="任务无响应",
            message=f"任务 {task.name} 长时间无响应，可能已挂起\n错误: {task.error}",
            task_id=task.id,
            timestamp=datetime.now(),
        )
        self.add_notification(notification)

        if self._dashboard:
            self._dashboard.update_task(task)

        if self._on_stale_task:
            try:
                if asyncio.iscoroutinefunction(self._on_stale_task):
                    asyncio.create_task(self._on_stale_task(task))
                else:
                    self._on_stale_task(task)
            except Exception as e:
                logger.error(f"调用外部无响应任务处理器失败: {e}")

    async def _safe_call(self, coro_func: Callable):
        try:
            if asyncio.iscoroutinefunction(coro_func):
                await asyncio.wait_for(coro_func(), timeout=30.0)
            else:
                coro_func()
        except asyncio.TimeoutError:
            self.add_log(LogEntry(
                timestamp=datetime.now(),
                level="ERROR",
                message="启动任务超时 (30s)",
            ))
        except Exception as e:
            self.add_log(LogEntry(
                timestamp=datetime.now(),
                level="ERROR",
                message=f"启动任务失败: {str(e)}",
            ))

    async def _notification_worker(self):
        while True:
            try:
                notification = await asyncio.wait_for(
                    self._notification_queue.get(),
                    timeout=1.0
                )
                try:
                    self._add_notification_ui(notification)
                except Exception as e:
                    logger.debug(f"添加通知 UI 失败: {e}")
                finally:
                    self._notification_queue.task_done()
            except asyncio.TimeoutError:
                continue
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"通知工作线程异常: {e}")
                await asyncio.sleep(1.0)

    def _add_notification_ui(self, notification: Notification):
        try:
            notif_list = self.query_one("#notification-list", Vertical)
            color_map = {
                "success": "green",
                "error": "red",
                "warning": "yellow",
                "info": "blue",
                "captcha_needed": "magenta",
            }
            color = color_map.get(notification.type.value, "white")
            time_str = notification.timestamp.strftime("%H:%M:%S")
            widget = Static(
                f"[{color}]{time_str}[/] [bold]{notification.title}[/]\n{notification.message}",
                classes="notification-item",
            )
            notif_list.mount(widget)

            while len(notif_list.children) > 100:
                notif_list.remove_children([notif_list.children[0]])
        except Exception as e:
            logger.debug(f"添加通知 UI 元素失败: {e}")

    def update_task(self, task: Task):
        try:
            if self._watchdog:
                self._watchdog.record_heartbeat(task)

            if self._dashboard:
                self._dashboard.update_task(task)
        except Exception as e:
            logger.debug(f"更新任务 UI 失败: {e}")

    def add_log(self, entry: LogEntry):
        try:
            if self._log_viewer:
                self._log_viewer.add_log(entry)
        except Exception as e:
            logger.debug(f"添加日志 UI 失败: {e}")

    def add_notification(self, notification: Notification):
        try:
            self._notification_queue.put_nowait(notification)
        except asyncio.QueueFull:
            logger.debug("通知队列已满，丢弃通知")
        except Exception as e:
            logger.debug(f"添加通知失败: {e}")

    def action_toggle_pause(self):
        self.is_paused = not self.is_paused
        status = "已暂停" if self.is_paused else "已继续"
        self.add_log(LogEntry(
            timestamp=datetime.now(),
            level="INFO",
            message=f"任务{status}",
        ))
        if self._on_pause:
            try:
                self._on_pause(self.is_paused)
            except Exception as e:
                logger.error(f"调用暂停回调失败: {e}")

    def action_clear_logs(self):
        if self._log_viewer:
            try:
                self._log_viewer.clear()
            except Exception as e:
                logger.debug(f"清除日志失败: {e}")
        self.add_log(LogEntry(
            timestamp=datetime.now(),
            level="INFO",
            message="日志已清除",
        ))

    def action_refresh(self):
        self.add_log(LogEntry(
            timestamp=datetime.now(),
            level="INFO",
            message="界面已刷新",
        ))

    def action_watchdog_status(self):
        if self._watchdog:
            health = self._watchdog.get_health_report()
            self.add_log(LogEntry(
                timestamp=datetime.now(),
                level="INFO",
                message=f"Watchdog 状态 - 总任务: {health['total_tasks']}, "
                        f"活跃: {health['active_tasks']}, "
                        f"无响应: {health['stale_tasks']}",
            ))

    async def on_unmount(self):
        if self._watchdog:
            self._watchdog.stop()
        logger.info("TUI 应用已关闭")
