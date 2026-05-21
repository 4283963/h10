from __future__ import annotations
import asyncio
import sys
from pathlib import Path
from datetime import datetime
from typing import Optional

import click
from loguru import logger
from rich.console import Console
from rich.table import Table

from .config import load_config, AppConfig
from .models import Task, LogEntry, Notification
from .scraper_engine import ScraperEngine

console = Console()


def setup_logging(log_file: str):
    Path(log_file).parent.mkdir(parents=True, exist_ok=True)
    logger.remove()
    logger.add(
        sys.stderr,
        level="INFO",
        format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | <cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> - <level>{message}</level>",
    )
    logger.add(
        log_file,
        level="DEBUG",
        rotation="10 MB",
        retention="7 days",
        encoding="utf-8",
    )


@click.group()
@click.option("--config", "-c", default="./config/config.yaml", help="配置文件路径")
@click.pass_context
def cli(ctx: click.Context, config: str):
    """闲鱼自动化运维 CLI 工具"""
    cfg = load_config(config)
    setup_logging(cfg.log_file)
    ctx.obj = {
        "config": cfg,
    }
    logger.info("闲鱼自动化运维工具启动")


@cli.command()
@click.option("--headless", is_flag=True, help="无头模式（不启动 TUI）")
@click.option("--max-tasks", type=int, help="最大并发任务数")
@click.pass_context
def run(ctx: click.Context, headless: bool, max_tasks: Optional[int]):
    """启动自动化任务（TUI 模式）"""
    config: AppConfig = ctx.obj["config"]

    if max_tasks:
        config.scraper.max_concurrent_tasks = max_tasks

    if headless:
        asyncio.run(_run_headless(config))
    else:
        _run_tui(config)


def _run_tui(config: AppConfig):
    from .cli_ui import AutomationApp

    engine = ScraperEngine(config)

    async def on_start():
        await engine.initialize(
            on_task_update=lambda task: app.update_task(task),
            on_log=lambda log: app.add_log(log),
            on_notification=lambda notif: app.add_notification(notif),
            on_obfuscation_event=lambda event: app.add_obfuscation_event(event),
            on_price_adjust=lambda event: app.add_price_adjust_event(event),
        )

        account_count = await engine.load_accounts()
        app.add_log(LogEntry(
            timestamp=datetime.now(),
            level="INFO",
            message=f"已加载 {account_count} 个账号",
        ))

        products = await engine.load_products()
        app.add_log(LogEntry(
            timestamp=datetime.now(),
            level="INFO",
            message=f"已加载 {len(products)} 个商品，开始上架...",
        ))

        async def publish_and_start_price_manager():
            await engine.start_publish(products)
            engine.start_price_manager(products)

        asyncio.create_task(publish_and_start_price_manager())

    def on_pause(paused: bool):
        engine.set_paused(paused)

    def on_stale_task(task: Task):
        asyncio.create_task(engine.handle_stale_task(task))

    app = AutomationApp(on_start=on_start, on_pause=on_pause, on_stale_task=on_stale_task)
    app.title = "闲鱼自动化运维控制台"
    app.run()


async def _run_headless(config: AppConfig):
    from rich.progress import Progress, SpinnerColumn, TextColumn, BarColumn, TaskProgressColumn, TimeElapsedColumn
    from rich.live import Live
    from rich.panel import Panel
    from rich.layout import Layout

    engine = ScraperEngine(config)

    tasks: dict[str, dict] = {}
    logs: list[LogEntry] = []

    def on_task_update(task: Task):
        tasks[task.id] = {
            "name": task.name,
            "status": task.status,
            "progress": task.progress,
            "current": task.current,
            "total": task.total,
            "message": task.message,
            "account": task.account,
        }

    def on_log(log: LogEntry):
        logs.append(log)
        if len(logs) > 20:
            logs.pop(0)

        level_colors = {
            "DEBUG": "dim",
            "INFO": "white",
            "WARNING": "yellow",
            "ERROR": "red",
            "SUCCESS": "green",
        }
        color = level_colors.get(log.level, "white")
        console.print(f"[{color}]{log.timestamp.strftime('%H:%M:%S')}[/] [{color}]{log.level: <8}[/] {log.message}")

    def on_notification(notif: Notification):
        pass

    await engine.initialize(
        on_task_update=on_task_update,
        on_log=on_log,
        on_notification=on_notification,
    )

    account_count = await engine.load_accounts()
    console.print(f"[cyan]已加载 {account_count} 个账号[/cyan]")

    products = await engine.load_products()
    console.print(f"[cyan]已加载 {len(products)} 个商品，开始上架...[/cyan]")

    await engine.start_publish(products)

    success_count = sum(1 for t in tasks.values() if t["status"].value == "success")
    fail_count = sum(1 for t in tasks.values() if t["status"].value == "failed")

    console.print(Panel.fit(
        f"[bold]任务完成[/bold]\n\n"
        f"成功: [green]{success_count}[/green]\n"
        f"失败: [red]{fail_count}[/red]",
        title="结果统计"
    ))


@cli.command("list-accounts")
@click.pass_context
def list_accounts(ctx: click.Context):
    """列出所有配置的账号"""
    config: AppConfig = ctx.obj["config"]

    async def _run():
        engine = ScraperEngine(config)
        await engine.initialize()
        accounts = await engine.account_manager.load_accounts(config.accounts_file)

        table = Table(title="账号列表")
        table.add_column("用户名", style="cyan")
        table.add_column("手机号", style="magenta")
        table.add_column("状态", style="green")
        table.add_column("代理", style="dim")

        for acc in accounts:
            table.add_row(
                acc.username,
                acc.phone or "-",
                acc.status.value,
                acc.proxy or "-",
            )

        console.print(table)

    asyncio.run(_run())


@cli.command("list-products")
@click.pass_context
def list_products(ctx: click.Context):
    """列出所有待上架商品"""
    config: AppConfig = ctx.obj["config"]

    async def _run():
        engine = ScraperEngine(config)
        await engine.initialize()
        products = await engine.load_products()

        table = Table(title="商品列表")
        table.add_column("ID", style="dim")
        table.add_column("标题", style="cyan")
        table.add_column("价格", style="green")
        table.add_column("分类", style="magenta")
        table.add_column("图片数", style="yellow")
        table.add_column("指定账号", style="blue")

        for prod in products:
            table.add_row(
                prod.id or "-",
                prod.title[:40] + "..." if len(prod.title) > 40 else prod.title,
                f"¥{prod.price}",
                prod.category or "-",
                str(len(prod.images)),
                prod.account or "-",
            )

        console.print(table)

    asyncio.run(_run())


@cli.command("publish")
@click.option("--product-id", help="指定商品 ID 单独发布")
@click.option("--account", help="指定使用的账号")
@click.pass_context
def publish(ctx: click.Context, product_id: Optional[str], account: Optional[str]):
    """发布商品（无头模式）"""
    config: AppConfig = ctx.obj["config"]

    async def _run():
        engine = ScraperEngine(config)

        logs: list[str] = []

        def on_log(log: LogEntry):
            logs.append(f"[{log.timestamp.strftime('%H:%M:%S')}] {log.level}: {log.message}")
            if len(logs) > 50:
                logs.pop(0)

        await engine.initialize(on_log=on_log)

        account_count = await engine.load_accounts()
        console.print(f"[cyan]已加载 {account_count} 个账号[/cyan]")

        products = await engine.load_products()

        if product_id:
            products = [p for p in products if p.id == product_id]
            if not products:
                console.print(f"[red]未找到商品 ID: {product_id}[/red]")
                return

        if account:
            for p in products:
                p.account = account

        console.print(f"[cyan]开始发布 {len(products)} 个商品...[/cyan]")

        await engine.start_publish(products)

        for log in logs:
            console.print(log)

    asyncio.run(_run())


@cli.command("test-notification")
@click.argument("message", default="测试通知")
@click.pass_context
def test_notification(ctx: click.Context, message: str):
    """测试 Telegram 通知"""
    config: AppConfig = ctx.obj["config"]

    if not config.telegram.enabled:
        console.print("[yellow]Telegram 通知未启用[/yellow]")
        return

    async def _run():
        from .tg_bot import TelegramBot
        from .models import Notification, NotificationType

        bot = TelegramBot(config.telegram)
        await bot.initialize()

        notification = Notification(
            type=NotificationType.INFO,
            title="测试通知",
            message=message,
        )
        await bot.send_notification(notification)

        console.print("[green]通知已发送，请检查 Telegram 频道[/green]")
        await asyncio.sleep(2)
        await bot.shutdown()

    asyncio.run(_run())


@cli.command("version")
def version():
    """显示版本信息"""
    from . import __version__
    console.print(f"[bold cyan]闲鱼自动化运维工具 v{__version__}[/bold cyan]")


if __name__ == "__main__":
    cli()
