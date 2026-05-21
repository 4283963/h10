from __future__ import annotations
import asyncio
import json
import yaml
from pathlib import Path
from datetime import datetime
from typing import Optional, Callable
from loguru import logger

from ..models import Account, AccountStatus, LogEntry
from ..config import ScraperConfig


class AccountManager:
    def __init__(self, config: ScraperConfig):
        self.config = config
        self.accounts: dict[str, Account] = {}
        self._lock = asyncio.Lock()
        self._cookie_dir = Path(config.cookie_dir)
        self._cookie_dir.mkdir(parents=True, exist_ok=True)

    async def load_accounts(self, accounts_file: str) -> list[Account]:
        path = Path(accounts_file)
        if not path.exists():
            logger.warning(f"账号配置文件不存在: {accounts_file}")
            return []

        with open(path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}

        accounts_data = data.get("accounts", [])
        loaded_accounts = []

        for acc_data in accounts_data:
            account = Account(
                username=acc_data["username"],
                password=acc_data.get("password", ""),
                phone=acc_data.get("phone"),
                proxy=acc_data.get("proxy"),
                cookie_path=acc_data.get("cookie_path"),
            )
            self.accounts[account.username] = account
            loaded_accounts.append(account)

        logger.info(f"已加载 {len(loaded_accounts)} 个账号")
        return loaded_accounts

    async def save_cookies(self, username: str, cookies: dict):
        cookie_path = self._cookie_dir / f"{username}_cookies.json"
        with open(cookie_path, "w", encoding="utf-8") as f:
            json.dump(cookies, f, ensure_ascii=False, indent=2)
        logger.info(f"已保存账号 {username} 的 cookies")

    async def load_cookies(self, username: str) -> Optional[dict]:
        cookie_path = self._cookie_dir / f"{username}_cookies.json"
        if not cookie_path.exists():
            return None
        try:
            with open(cookie_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            logger.error(f"加载 cookies 失败: {e}")
            return None

    async def update_account_status(self, username: str, status: AccountStatus):
        async with self._lock:
            if username in self.accounts:
                self.accounts[username].status = status
                if status == AccountStatus.ONLINE:
                    self.accounts[username].last_login = datetime.now()

    async def get_online_accounts(self) -> list[Account]:
        return [
            acc for acc in self.accounts.values()
            if acc.status == AccountStatus.ONLINE
        ]

    async def get_account(self, username: str) -> Optional[Account]:
        return self.accounts.get(username)

    async def get_next_available_account(self) -> Optional[Account]:
        for acc in self.accounts.values():
            if acc.status == AccountStatus.ONLINE:
                return acc
        return None
