from __future__ import annotations
import asyncio
import random
import yaml
from dataclasses import dataclass, field
from pathlib import Path
from datetime import datetime, timedelta
from typing import Optional, Callable
from loguru import logger

from ..models import Product, Task, TaskStatus, LogEntry, Notification, NotificationType
from ..obfuscator import BehaviorObfuscator


@dataclass
class PriceAdjustEvent:
    """价格调整事件"""
    product_id: str
    product_title: str
    old_price: float
    new_price: float
    base_price: float
    random_factor: float
    direction: str  # "up" or "down"
    timestamp: datetime
    account: Optional[str] = None
    success: bool = False
    error: Optional[str] = None

    def to_log_message(self) -> str:
        arrow = "↑" if self.direction == "up" else "↓"
        pct_change = ((self.new_price - self.old_price) / self.old_price) * 100
        return (
            f"💰 价格微调: {self.product_title[:30]}... | "
            f"¥{self.old_price:.2f} {arrow} ¥{self.new_price:.2f} "
            f"({pct_change:+.1f}%) | 波动因子: ±{self.random_factor:.2%}"
        )


@dataclass
class PriceStrategy:
    """价格调整策略"""
    random_factor: float = 0.05  # ±5% 波动
    base_price_field: str = "price"
    adjust_interval_hours: int = 1
    min_price: Optional[float] = None
    max_price: Optional[float] = None
    prefer_direction: str = "random"  # "up", "down", "random"
    active_hours: Optional[list[int]] = None  # 活跃时段，如 [9, 12, 18, 21]


class PriceManager:
    """
    价格管理器 - 后台静默运行，定时微调商品价格以获取流量曝光

    价格公式: Price_current = Price_base × (1 ± random_factor)
    """

    def __init__(
        self,
        config_path: str = "./config/price_strategy.yaml",
        obfuscator: Optional[BehaviorObfuscator] = None,
        on_price_adjust: Optional[Callable[[PriceAdjustEvent], None]] = None,
        on_log: Optional[Callable[[LogEntry], None]] = None,
        on_notification: Optional[Callable[[Notification], None]] = None,
        on_task_update: Optional[Callable[[Task], None]] = None,
    ):
        self.config_path = config_path
        self.obfuscator = obfuscator
        self.on_price_adjust = on_price_adjust
        self.on_log = on_log
        self.on_notification = on_notification
        self.on_task_update = on_task_update

        self.strategy = self._load_strategy()
        self._products: dict[str, Product] = {}
        self._price_history: dict[str, list[PriceAdjustEvent]] = {}
        self._last_adjust_time: dict[str, datetime] = {}

        self._scheduler_task: Optional[asyncio.Task] = None
        self._is_running = False
        self._is_paused = False

        self._adjust_count = 0
        self._success_count = 0
        self._fail_count = 0

    def _load_strategy(self) -> PriceStrategy:
        path = Path(self.config_path)
        if not path.exists():
            logger.warning(f"价格策略配置文件不存在，使用默认策略")
            return PriceStrategy()

        try:
            with open(path, "r", encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}

            strategy = PriceStrategy(
                random_factor=float(data.get("random_factor", 0.05)),
                base_price_field=data.get("base_price_field", "price"),
                adjust_interval_hours=int(data.get("adjust_interval_hours", 1)),
                min_price=float(data["min_price"]) if data.get("min_price") else None,
                max_price=float(data["max_price"]) if data.get("max_price") else None,
                prefer_direction=data.get("prefer_direction", "random"),
                active_hours=data.get("active_hours"),
            )
            logger.info(f"已加载价格策略: ±{strategy.random_factor:.0%}, "
                       f"每 {strategy.adjust_interval_hours} 小时调整一次")
            return strategy
        except Exception as e:
            logger.error(f"加载价格策略失败: {e}，使用默认策略")
            return PriceStrategy()

    def register_products(self, products: list[Product]):
        """注册需要监控的商品"""
        for product in products:
            if product.id:
                self._products[product.id] = product
                if product.id not in self._price_history:
                    self._price_history[product.id] = []
        logger.info(f"已注册 {len(products)} 个商品到价格监控")

    def unregister_product(self, product_id: str):
        """取消注册商品"""
        self._products.pop(product_id, None)
        self._last_adjust_time.pop(product_id, None)

    def calculate_new_price(self, product: Product) -> tuple[float, float, str]:
        """
        根据公式计算新价格
        返回: (new_price, random_factor_used, direction)
        """
        base_price = product.price

        if self.strategy.prefer_direction == "up":
            direction = "up"
            factor = random.uniform(0, self.strategy.random_factor)
        elif self.strategy.prefer_direction == "down":
            direction = "down"
            factor = -random.uniform(0, self.strategy.random_factor)
        else:
            direction = random.choice(["up", "down"])
            factor = random.uniform(0, self.strategy.random_factor)
            if direction == "down":
                factor = -factor

        new_price = base_price * (1 + factor)

        if self.strategy.min_price is not None:
            new_price = max(new_price, self.strategy.min_price)
        if self.strategy.max_price is not None:
            new_price = min(new_price, self.strategy.max_price)

        new_price = round(new_price, 2)

        return new_price, abs(factor), direction

    def _should_adjust_now(self, product: Product) -> bool:
        """判断是否应该在此时调整价格"""
        if product.id in self._last_adjust_time:
            last_time = self._last_adjust_time[product.id]
            min_interval = timedelta(hours=self.strategy.adjust_interval_hours * 0.8)
            if datetime.now() - last_time < min_interval:
                return False

        if self.strategy.active_hours:
            current_hour = datetime.now().hour
            if current_hour not in self.strategy.active_hours:
                return False

        return True

    async def adjust_price(self, product: Product) -> PriceAdjustEvent:
        """调整单个商品价格"""
        new_price, factor, direction = self.calculate_new_price(product)
        old_price = product.price

        event = PriceAdjustEvent(
            product_id=product.id or "",
            product_title=product.title,
            old_price=old_price,
            new_price=new_price,
            base_price=old_price,
            random_factor=factor,
            direction=direction,
            timestamp=datetime.now(),
            account=product.account,
        )

        try:
            if self.obfuscator:
                await self.obfuscator.before_request("price_adjust")

            await asyncio.sleep(random.uniform(0.5, 2.0))

            product.price = new_price
            event.success = True

            self._last_adjust_time[product.id or ""] = datetime.now()
            self._price_history.setdefault(product.id or "", []).append(event)

            self._adjust_count += 1
            self._success_count += 1

            self._log("INFO", event.to_log_message(), account=product.account)

            if self.on_price_adjust:
                try:
                    self.on_price_adjust(event)
                except Exception as e:
                    logger.debug(f"价格调整回调异常: {e}")

            logger.info(f"价格调整成功: {product.title} ¥{old_price:.2f} → ¥{new_price:.2f}")

        except Exception as e:
            event.success = False
            event.error = str(e)
            self._fail_count += 1
            self._log("ERROR", f"价格调整失败: {product.title} - {e}", account=product.account)
            raise

        return event

    async def _adjust_all_eligible(self):
        """调整所有符合条件的商品价格"""
        if self._is_paused:
            return

        products_to_adjust = [
            p for p in self._products.values()
            if p.status == TaskStatus.SUCCESS and p.publish_url and self._should_adjust_now(p)
        ]

        if not products_to_adjust:
            return

        task_id = f"price_adjust_{datetime.now().timestamp()}"
        task = Task(
            id=task_id,
            name=f"价格微调批次 ({len(products_to_adjust)} 个商品)",
            total=len(products_to_adjust),
            status=TaskStatus.RUNNING,
        )
        self._update_task(task)

        self._log("INFO", f"开始批量价格微调，共 {len(products_to_adjust)} 个商品")

        for idx, product in enumerate(products_to_adjust):
            if self._is_paused or not self._is_running:
                break

            try:
                task.update(current=idx + 1, message=f"调整: {product.title[:20]}...")
                self._update_task(task)

                await self.adjust_price(product)

            except Exception as e:
                logger.debug(f"调整商品价格失败: {product.title} - {e}")

        task.complete(success=True)
        self._update_task(task)
        self._log("INFO", f"价格微调批次完成，成功 {self._success_count}/{self._adjust_count}")

    async def _scheduler_loop(self):
        """后台调度循环"""
        logger.info("价格管理调度器已启动")

        check_interval = 60  # 每分钟检查一次

        while self._is_running:
            try:
                if not self._is_paused:
                    await self._adjust_all_eligible()

                await asyncio.sleep(check_interval)

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"价格调度器异常: {e}")
                await asyncio.sleep(check_interval)

        logger.info("价格管理调度器已停止")

    def start(self):
        """启动价格管理器"""
        if self._is_running:
            return

        self._is_running = True
        self._scheduler_task = asyncio.create_task(self._scheduler_loop())
        self._log("INFO", f"价格管理器已启动，策略: ±{self.strategy.random_factor:.0%} / {self.strategy.adjust_interval_hours}h")

    async def stop(self):
        """停止价格管理器"""
        self._is_running = False

        if self._scheduler_task and not self._scheduler_task.done():
            self._scheduler_task.cancel()
            try:
                await self._scheduler_task
            except asyncio.CancelledError:
                pass

        self._log("INFO", "价格管理器已停止")

    def pause(self):
        """暂停价格调整"""
        self._is_paused = True
        self._log("INFO", "价格管理器已暂停")

    def resume(self):
        """恢复价格调整"""
        self._is_paused = False
        self._log("INFO", "价格管理器已恢复")

    def _log(self, level: str, message: str, account: str = None):
        entry = LogEntry(
            timestamp=datetime.now(),
            level=level,
            message=message,
            task_id="price_manager",
            account=account,
        )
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

    def get_price_history(self, product_id: str, limit: int = 10) -> list[PriceAdjustEvent]:
        """获取商品价格历史"""
        history = self._price_history.get(product_id, [])
        return history[-limit:]

    def get_stats(self) -> dict:
        """获取统计信息"""
        return {
            "products_monitored": len(self._products),
            "total_adjustments": self._adjust_count,
            "success": self._success_count,
            "failed": self._fail_count,
            "is_running": self._is_running,
            "is_paused": self._is_paused,
            "strategy": {
                "random_factor": self.strategy.random_factor,
                "interval_hours": self.strategy.adjust_interval_hours,
            },
        }
