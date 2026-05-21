from __future__ import annotations
import asyncio
import io
from typing import Optional
from loguru import logger

from ..config import TelegramConfig
from ..models import Notification, NotificationType


class TelegramBot:
    def __init__(self, config: TelegramConfig):
        self.config = config
        self._application = None
        self._queue: asyncio.Queue[Notification] = asyncio.Queue()
        self._worker_task: Optional[asyncio.Task] = None
        self._is_running = False

    async def initialize(self):
        if not self.config.enabled or not self.config.bot_token:
            logger.warning("Telegram bot 未启用或未配置 token")
            return

        try:
            from telegram import Bot
            from telegram.ext import ApplicationBuilder

            self._application = ApplicationBuilder().token(self.config.bot_token).build()
            await self._application.initialize()
            await self._application.start()

            self._is_running = True
            self._worker_task = asyncio.create_task(self._notification_worker())

            logger.info("Telegram bot 初始化成功")

            await self._send_message(
                chat_id=self.config.channel_id,
                text="🤖 闲鱼自动化运维机器人已启动\n\n系统就绪，等待任务...",
                parse_mode="Markdown",
            )

        except ImportError:
            logger.error("python-telegram-bot 未安装，Telegram 通知功能不可用")
        except Exception as e:
            logger.error(f"Telegram bot 初始化失败: {e}")

    async def _notification_worker(self):
        while self._is_running:
            try:
                notification = await self._queue.get()
                try:
                    await self._process_notification(notification)
                except Exception as e:
                    logger.error(f"处理 Telegram 通知失败: {e}")
                finally:
                    self._queue.task_done()
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"通知工作线程异常: {e}")
                await asyncio.sleep(1)

    async def _process_notification(self, notification: Notification):
        if not self._should_send(notification):
            return

        message = self._format_message(notification)

        try:
            await self._send_message(
                chat_id=self.config.channel_id,
                text=message,
                parse_mode="Markdown",
            )
            logger.debug(f"Telegram 通知已发送: {notification.title}")
        except Exception as e:
            logger.error(f"发送 Telegram 通知失败: {e}")

    def _should_send(self, notification: Notification) -> bool:
        if not self.config.enabled:
            return False

        if notification.type == NotificationType.SUCCESS and not self.config.notify_on_success:
            return False
        if notification.type == NotificationType.ERROR and not self.config.notify_on_error:
            return False
        if notification.type == NotificationType.CAPTCHA_NEEDED and not self.config.notify_on_captcha:
            return False

        return True

    def _format_message(self, notification: Notification) -> str:
        icon_map = {
            NotificationType.SUCCESS: "✅",
            NotificationType.ERROR: "❌",
            NotificationType.WARNING: "⚠️",
            NotificationType.INFO: "ℹ️",
            NotificationType.CAPTCHA_NEEDED: "🔐",
        }

        icon = icon_map.get(notification.type, "📢")
        time_str = notification.timestamp.strftime("%Y-%m-%d %H:%M:%S")

        lines = [
            f"{icon} *{notification.title}*",
            f"⏰ {time_str}",
        ]

        if notification.task_id:
            lines.append(f"🔗 任务 ID: `{notification.task_id}`")

        if notification.account:
            lines.append(f"👤 账号: `{notification.account}`")

        lines.append("")
        lines.append(notification.message)

        return "\n".join(lines)

    async def send_notification(self, notification: Notification):
        if not self.config.enabled or not self._is_running:
            return

        await self._queue.put(notification)

    async def _send_message(
        self,
        chat_id: str,
        text: str,
        parse_mode: Optional[str] = None,
    ):
        if not self._application:
            raise Exception("Telegram bot 未初始化")

        await self._application.bot.send_message(
            chat_id=chat_id,
            text=text,
            parse_mode=parse_mode,
            disable_web_page_preview=True,
        )

    async def send_photo(
        self,
        chat_id: str,
        photo: bytes,
        caption: Optional[str] = None,
    ):
        if not self._application:
            raise Exception("Telegram bot 未初始化")

        from telegram import InputFile

        await self._application.bot.send_photo(
            chat_id=chat_id,
            photo=InputFile(io.BytesIO(photo)),
            caption=caption,
            parse_mode="Markdown",
        )

    async def send_document(
        self,
        chat_id: str,
        document: bytes,
        filename: str,
        caption: Optional[str] = None,
    ):
        if not self._application:
            raise Exception("Telegram bot 未初始化")

        from telegram import InputFile

        await self._application.bot.send_document(
            chat_id=chat_id,
            document=InputFile(io.BytesIO(document), filename=filename),
            caption=caption,
            parse_mode="Markdown",
        )

    async def shutdown(self):
        self._is_running = False

        if self._worker_task:
            self._worker_task.cancel()
            try:
                await self._worker_task
            except asyncio.CancelledError:
                pass

        if self._application:
            try:
                await self._send_message(
                    chat_id=self.config.channel_id,
                    text="🤖 闲鱼自动化运维机器人已关闭\n\n再见！",
                    parse_mode="Markdown",
                )
            except Exception as e:
                logger.error(f"发送关闭消息失败: {e}")

            await self._application.stop()
            await self._application.shutdown()
            self._application = None

        logger.info("Telegram bot 已关闭")
