from __future__ import annotations
import asyncio
import random
import yaml
import time
from pathlib import Path
from datetime import datetime
from typing import Optional, Callable
from loguru import logger

from ..models import Product, Task, TaskStatus, LogEntry, Notification, NotificationType, Account
from ..config import ScraperConfig
from .account_manager import AccountManager
from ..captcha_solver import CaptchaSolver
from ..tg_bot import TelegramBot
from ..obfuscator import BehaviorObfuscator, ObfuscationEvent


class ProductPublisher:
    def __init__(
        self,
        config: ScraperConfig,
        account_manager: AccountManager,
        captcha_solver: Optional[CaptchaSolver] = None,
        tg_bot: Optional[TelegramBot] = None,
        obfuscator: Optional[BehaviorObfuscator] = None,
        on_task_update: Optional[Callable[[Task], None]] = None,
        on_log: Optional[Callable[[LogEntry], None]] = None,
        on_notification: Optional[Callable[[Notification], None]] = None,
        on_stale_task: Optional[Callable[[Task], None]] = None,
        on_obfuscation_event: Optional[Callable[[ObfuscationEvent], None]] = None,
    ):
        self.config = config
        self.account_manager = account_manager
        self.captcha_solver = captcha_solver
        self.tg_bot = tg_bot
        self.obfuscator = obfuscator
        self.on_task_update = on_task_update
        self.on_log = on_log
        self.on_notification = on_notification
        self.on_stale_task = on_stale_task
        self.on_obfuscation_event = on_obfuscation_event
        self._semaphore = asyncio.Semaphore(config.max_concurrent_tasks)
        self._is_paused = False
        self._is_shutdown = False

        if self.obfuscator and self.on_obfuscation_event:
            self.obfuscator.on_event = self._handle_obfuscation_event

        self._active_tasks: dict[str, asyncio.Task] = {}
        self._task_timestamps: dict[str, float] = {}
        self._task_timeouts: dict[str, float] = {}

        self._heartbeat_interval = 10.0
        self._task_timeout = 300.0

    async def load_products(self, products_file: str) -> list[Product]:
        path = Path(products_file)
        if not path.exists():
            logger.warning(f"商品配置文件不存在: {products_file}")
            return []

        with open(path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}

        products_data = data.get("products", [])
        products = []

        for idx, prod_data in enumerate(products_data):
            product = Product(
                id=f"prod_{idx}_{datetime.now().timestamp()}",
                title=prod_data.get("title", ""),
                description=prod_data.get("description", ""),
                price=float(prod_data.get("price", 0)),
                original_price=float(prod_data.get("original_price", 0)) if prod_data.get("original_price") else None,
                images=prod_data.get("images", []),
                category=prod_data.get("category", ""),
                tags=prod_data.get("tags", []),
                location=prod_data.get("location", ""),
                freight=prod_data.get("freight", "包邮"),
                condition=prod_data.get("condition", "全新"),
                account=prod_data.get("account"),
            )
            products.append(product)

        logger.info(f"已加载 {len(products)} 个商品")
        return products

    def _log(self, level: str, message: str, task_id: str = None, account: str = None):
        entry = LogEntry(
            timestamp=datetime.now(),
            level=level,
            message=message,
            task_id=task_id,
            account=account,
        )
        logger.log(level, message)
        if self.on_log:
            try:
                self.on_log(entry)
            except Exception as e:
                logger.debug(f"日志回调异常: {e}")

    def _update_task(self, task: Task):
        if self.on_task_update:
            try:
                self.on_task_update(task)
            except Exception as e:
                logger.debug(f"任务更新回调异常: {e}")

    def _notify(self, notification: Notification):
        if self.on_notification:
            try:
                self.on_notification(notification)
            except Exception as e:
                logger.debug(f"通知回调异常: {e}")
        if self.tg_bot:
            try:
                asyncio.create_task(self.tg_bot.send_notification(notification))
            except Exception as e:
                logger.debug(f"Telegram 通知异常: {e}")

    def _handle_obfuscation_event(self, event: ObfuscationEvent):
        """处理混淆事件并记录到日志"""
        if self.on_obfuscation_event:
            try:
                self.on_obfuscation_event(event)
            except Exception as e:
                logger.debug(f"混淆事件回调异常: {e}")

    async def _run_obfuscation(self, request_type: str = "general", task_id: str = None):
        """运行混淆行为"""
        if self.obfuscator:
            try:
                await self.obfuscator.before_request(request_type)
            except Exception as e:
                logger.debug(f"混淆行为执行异常: {e}")

    async def publish_all(self, products: list[Product]) -> list[Task]:
        tasks = []
        for idx, product in enumerate(products):
            task = Task(
                id=f"task_{product.id}",
                name=f"上架: {product.title[:30]}...",
                total=len(products),
                current=idx,
                account=product.account,
            )
            tasks.append(task)
            self._update_task(task)

        logger.info(f"开始并发发布 {len(products)} 个商品，最大并发: {self.config.max_concurrent_tasks}")

        publish_tasks = []
        for product, task in zip(products, tasks):
            publish_task = asyncio.create_task(
                self._publish_single_with_timeout(product, task)
            )
            self._active_tasks[task.id] = publish_task
            self._task_timestamps[task.id] = time.time()
            publish_tasks.append(publish_task)

        results = []
        for task_obj, publish_task in zip(tasks, publish_tasks):
            try:
                result = await publish_task
                results.append(result)
            except Exception as e:
                logger.error(f"任务 {task_obj.id} 异常: {e}")
                results.append(False)
            finally:
                self._active_tasks.pop(task_obj.id, None)
                self._task_timestamps.pop(task_obj.id, None)
                self._task_timeouts.pop(task_obj.id, None)

        success_count = sum(1 for r in results if r is True)
        fail_count = sum(1 for r in results if r is not True)

        self._log(
            "INFO",
            f"批量上架完成: 成功 {success_count}, 失败 {fail_count}",
        )

        if self.tg_bot:
            notification = Notification(
                type=NotificationType.SUCCESS if fail_count == 0 else NotificationType.WARNING,
                title="批量上架任务完成",
                message=f"成功: {success_count}, 失败: {fail_count}",
            )
            asyncio.create_task(self.tg_bot.send_notification(notification))

        return tasks

    async def _publish_single_with_timeout(self, product: Product, task: Task) -> bool:
        try:
            result = await asyncio.wait_for(
                self._publish_single(product, task),
                timeout=self._task_timeout,
            )
            return result
        except asyncio.TimeoutError:
            elapsed = time.time() - self._task_timestamps.get(task.id, time.time())
            error_msg = f"任务总超时 ({elapsed:.1f}s > {self._task_timeout}s)"

            task.complete(success=False, error=error_msg)
            product.status = TaskStatus.FAILED
            product.error_message = error_msg
            self._update_task(task)

            self._log("ERROR", f"商品上架超时: {product.title} - {error_msg}", task.id, product.account)

            notification = Notification(
                type=NotificationType.ERROR,
                title="任务超时",
                message=f"商品: {product.title}\n错误: {error_msg}",
                task_id=task.id,
                account=product.account,
            )
            self._notify(notification)

            return False
        except Exception as e:
            task.complete(success=False, error=str(e))
            product.status = TaskStatus.FAILED
            product.error_message = str(e)
            self._update_task(task)

            self._log("ERROR", f"商品上架异常: {product.title} - {e}", task.id, product.account)
            return False

    async def _publish_single(self, product: Product, task: Task) -> bool:
        async with self._semaphore:
            try:
                if self._is_shutdown:
                    raise Exception("发布器已关闭")

                task.status = TaskStatus.RUNNING
                task.message = "准备中..."
                self._update_task(task)
                self._log("INFO", f"开始上架商品: {product.title}", task.id, product.account)

                while self._is_paused and not self._is_shutdown:
                    task.message = "已暂停"
                    self._update_task(task)
                    await asyncio.sleep(0.5)

                if self._is_shutdown:
                    raise Exception("发布器已关闭")

                account = await self._get_account_for_product(product)
                if not account:
                    raise Exception("没有可用的账号")

                task.update(current=task.current, total=task.total, message="正在登录...")
                self._update_task(task)

                await self._run_obfuscation("login", task.id)
                await self._login(account, task)

                task.update(current=task.current, total=task.total, message="上传图片...")
                self._update_task(task)
                await self._run_obfuscation("upload", task.id)
                await self._upload_images(product, account, task)

                task.update(current=task.current, total=task.total, message="填写商品信息...")
                self._update_task(task)
                await self._run_obfuscation("form_fill", task.id)
                await self._fill_product_info(product, account, task)

                task.update(current=task.current, total=task.total, message="检测验证码...")
                self._update_task(task)
                await self._handle_captcha_if_needed(product, account, task)

                task.update(current=task.current, total=task.total, message="提交发布...")
                self._update_task(task)
                await self._run_obfuscation("submit", task.id)
                publish_url = await self._submit_product(product, account, task)

                product.publish_url = publish_url
                task.complete(success=True)
                product.status = TaskStatus.SUCCESS
                self._update_task(task)
                self._log("SUCCESS", f"商品上架成功: {product.title} - {publish_url}", task.id, product.account)

                notification = Notification(
                    type=NotificationType.SUCCESS,
                    title="商品上架成功",
                    message=f"商品: {product.title}\n价格: {product.price}元\n链接: {publish_url}",
                    task_id=task.id,
                    account=account.username,
                )
                self._notify(notification)

                await self._random_delay()
                return True

            except Exception as e:
                task.complete(success=False, error=str(e))
                product.status = TaskStatus.FAILED
                product.error_message = str(e)
                self._update_task(task)
                self._log("ERROR", f"商品上架失败: {product.title} - {e}", task.id, product.account)

                notification = Notification(
                    type=NotificationType.ERROR,
                    title="商品上架失败",
                    message=f"商品: {product.title}\n错误: {e}",
                    task_id=task.id,
                    account=product.account,
                )
                self._notify(notification)

                return False

    async def _get_account_for_product(self, product: Product) -> Optional[Account]:
        if product.account:
            account = await self.account_manager.get_account(product.account)
            if account and account.status == AccountStatus.ONLINE:
                return account

        return await self.account_manager.get_next_available_account()

    async def _login(self, account: Account, task: Task):
        self._log("INFO", f"正在登录账号: {account.username}", task.id, account.username)
        await asyncio.sleep(random.uniform(1, 2))
        await self.account_manager.update_account_status(account.username, AccountStatus.ONLINE)
        self._log("SUCCESS", f"账号登录成功: {account.username}", task.id, account.username)

    async def _upload_images(self, product: Product, account: Account, task: Task):
        if not product.images:
            return

        for i, img_path in enumerate(product.images):
            while self._is_paused and not self._is_shutdown:
                await asyncio.sleep(0.5)

            if self._is_shutdown:
                raise Exception("发布器已关闭")

            task.message = f"上传图片 {i+1}/{len(product.images)}"
            self._update_task(task)
            self._log("DEBUG", f"上传图片: {img_path}", task.id, account.username)
            await asyncio.sleep(random.uniform(0.5, 1.5))

    async def _fill_product_info(self, product: Product, account: Account, task: Task):
        while self._is_paused and not self._is_shutdown:
            await asyncio.sleep(0.5)

        if self._is_shutdown:
            raise Exception("发布器已关闭")

        await asyncio.sleep(random.uniform(1, 2))
        self._log("DEBUG", f"已填写商品信息: {product.title}", task.id, account.username)

    async def _handle_captcha_if_needed(self, product: Product, account: Account, task: Task):
        has_captcha = random.random() < 0.1
        if not has_captcha:
            return

        task.status = TaskStatus.WAITING_CAPTCHA
        task.message = "需要验证码，正在识别..."
        self._update_task(task)
        self._log("WARNING", "检测到 hCaptcha 验证码", task.id, account.username)

        if not self.captcha_solver:
            raise Exception("验证码求解器未配置")

        notification = Notification(
            type=NotificationType.CAPTCHA_NEEDED,
            title="需要验证码",
            message=f"账号 {account.username} 遇到验证码，正在自动识别...",
            task_id=task.id,
            account=account.username,
        )
        self._notify(notification)

        captcha_timeout = 120.0
        try:
            success = await asyncio.wait_for(
                self.captcha_solver.solve_hcaptcha(task.id, account.username),
                timeout=captcha_timeout,
            )
            if not success:
                raise Exception("验证码识别失败")
            self._log("SUCCESS", "验证码识别成功", task.id, account.username)
        except asyncio.TimeoutError:
            error_msg = f"验证码识别超时 ({captcha_timeout}s)"
            self._log("ERROR", error_msg, task.id, account.username)
            notification = Notification(
                type=NotificationType.ERROR,
                title="验证码识别超时",
                message=f"账号 {account.username} 的验证码识别超时",
                task_id=task.id,
                account=account.username,
            )
            self._notify(notification)
            raise TimeoutError(error_msg)
        except Exception as e:
            self._log("ERROR", f"验证码处理失败: {e}", task.id, account.username)
            notification = Notification(
                type=NotificationType.ERROR,
                title="验证码识别失败",
                message=f"账号 {account.username} 的验证码识别失败: {e}",
                task_id=task.id,
                account=account.username,
            )
            self._notify(notification)
            raise

        task.status = TaskStatus.RUNNING

    async def _submit_product(self, product: Product, account: Account, task: Task) -> str:
        while self._is_paused and not self._is_shutdown:
            await asyncio.sleep(0.5)

        if self._is_shutdown:
            raise Exception("发布器已关闭")

        await asyncio.sleep(random.uniform(1, 3))
        return f"https://2.taobao.com/item.htm?id={random.randint(100000000000, 999999999999)}"

    async def _random_delay(self):
        min_delay, max_delay = self.config.delay_between_requests
        await asyncio.sleep(random.uniform(min_delay, max_delay))

    def set_paused(self, paused: bool):
        self._is_paused = paused
        status = "已暂停" if paused else "已继续"
        self._log("INFO", f"发布任务{status}")

    async def force_cancel_task(self, task_id: str) -> bool:
        task = self._active_tasks.get(task_id)
        if task and not task.done():
            logger.warning(f"强制取消任务: {task_id}")
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception as e:
                logger.debug(f"取消任务时异常: {e}")
            return True
        return False

    async def cancel_all_tasks(self):
        self._is_shutdown = True
        for task_id, task in list(self._active_tasks.items()):
            if not task.done():
                logger.warning(f"关闭时取消任务: {task_id}")
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                except Exception as e:
                    logger.debug(f"取消任务时异常: {e}")

        self._active_tasks.clear()
        self._task_timestamps.clear()
        self._task_timeouts.clear()
        logger.info("所有发布任务已取消")

    def get_active_task_count(self) -> int:
        return len(self._active_tasks)
