from __future__ import annotations
import asyncio
from typing import Optional, Callable
from loguru import logger

from ..models import Task, LogEntry, Notification, Product
from ..config import AppConfig
from .account_manager import AccountManager
from .publisher import ProductPublisher
from ..captcha_solver import CaptchaSolver
from ..tg_bot import TelegramBot
from ..obfuscator import BehaviorObfuscator, ObfuscationEvent
from ..price_manager import PriceManager, PriceAdjustEvent


class ScraperEngine:
    def __init__(self, config: AppConfig):
        self.config = config
        self.account_manager = AccountManager(config.scraper)
        self.captcha_solver: Optional[CaptchaSolver] = None
        self.tg_bot: Optional[TelegramBot] = None
        self.obfuscator: Optional[BehaviorObfuscator] = None
        self.price_manager: Optional[PriceManager] = None
        self.publisher: Optional[ProductPublisher] = None
        self._is_running = False

    async def initialize(
        self,
        on_task_update: Optional[Callable[[Task], None]] = None,
        on_log: Optional[Callable[[LogEntry], None]] = None,
        on_notification: Optional[Callable[[Notification], None]] = None,
        on_stale_task: Optional[Callable[[Task], None]] = None,
        on_obfuscation_event: Optional[Callable[[ObfuscationEvent], None]] = None,
        on_price_adjust: Optional[Callable[[PriceAdjustEvent], None]] = None,
    ):
        if self.config.captcha.api_endpoint:
            self.captcha_solver = CaptchaSolver(self.config.captcha)

        if self.config.telegram.enabled and self.config.telegram.bot_token:
            self.tg_bot = TelegramBot(self.config.telegram)
            await self.tg_bot.initialize()

        if self.config.obfuscator.enabled:
            self.obfuscator = BehaviorObfuscator(
                enabled=True,
                aggressive_level=self.config.obfuscator.aggressive_level,
                on_event=on_obfuscation_event,
            )
            logger.info(f"行为混淆器已启用，攻击等级: {self.config.obfuscator.aggressive_level}")

        if self.config.price_manager.enabled:
            self.price_manager = PriceManager(
                config_path=self.config.price_manager.strategy_file,
                obfuscator=self.obfuscator,
                on_price_adjust=on_price_adjust,
                on_log=on_log,
                on_notification=on_notification,
                on_task_update=on_task_update,
            )
            logger.info("价格管理器已初始化")

        self.publisher = ProductPublisher(
            config=self.config.scraper,
            account_manager=self.account_manager,
            captcha_solver=self.captcha_solver,
            tg_bot=self.tg_bot,
            obfuscator=self.obfuscator,
            on_task_update=on_task_update,
            on_log=on_log,
            on_notification=on_notification,
            on_stale_task=on_stale_task,
            on_obfuscation_event=on_obfuscation_event,
        )

        logger.info("Scraper engine initialized")

    def start_price_manager(self, products: list[Product]):
        """启动价格管理器"""
        if self.price_manager:
            self.price_manager.register_products(products)
            if self.config.price_manager.auto_start:
                self.price_manager.start()
                logger.info("价格管理器已启动")

    def toggle_price_manager(self, enable: Optional[bool] = None) -> bool:
        """切换价格管理器状态"""
        if not self.price_manager:
            return False

        if enable is None:
            enable = not self.price_manager._is_running

        if enable:
            self.price_manager.start()
        else:
            asyncio.create_task(self.price_manager.stop())

        return enable

    async def handle_stale_task(self, task: Task):
        """处理无响应任务 - 由 Watchdog 调用"""
        logger.warning(f"处理无响应任务: {task.id}")

        if self.publisher:
            try:
                await self.publisher.force_cancel_task(task.id)
            except Exception as e:
                logger.error(f"取消无响应任务失败: {e}")

        if self.captcha_solver:
            try:
                await self.captcha_solver.force_cleanup()
            except Exception as e:
                logger.error(f"清理验证码求解器失败: {e}")

    async def load_accounts(self) -> int:
        accounts = await self.account_manager.load_accounts(self.config.accounts_file)
        return len(accounts)

    async def load_products(self) -> list[Product]:
        if not self.publisher:
            raise Exception("Publisher not initialized")
        return await self.publisher.load_products(self.config.products_file)

    async def start_publish(self, products: Optional[list[Product]] = None) -> list[Task]:
        if not self.publisher:
            raise Exception("Publisher not initialized")

        self._is_running = True

        if products is None:
            products = await self.load_products()

        logger.info(f"开始发布 {len(products)} 个商品")
        tasks = await self.publisher.publish_all(products)

        self._is_running = False
        return tasks

    def set_paused(self, paused: bool):
        if self.publisher:
            self.publisher.set_paused(paused)

    async def shutdown(self):
        self._is_running = False

        if self.price_manager:
            await self.price_manager.stop()

        if self.captcha_solver:
            await self.captcha_solver.shutdown()

        if self.tg_bot:
            await self.tg_bot.shutdown()

        if self.publisher:
            await self.publisher.cancel_all_tasks()

        logger.info("Scraper engine shutdown")
