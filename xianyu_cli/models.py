from __future__ import annotations
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional
from datetime import datetime


class TaskStatus(Enum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCESS = "success"
    FAILED = "failed"
    WAITING_CAPTCHA = "waiting_captcha"
    PAUSED = "paused"


class AccountStatus(Enum):
    OFFLINE = "offline"
    ONLINE = "online"
    BANNED = "banned"
    NEED_LOGIN = "need_login"


@dataclass
class Account:
    username: str
    password: str
    phone: Optional[str] = None
    cookie_path: Optional[str] = None
    status: AccountStatus = AccountStatus.OFFLINE
    last_login: Optional[datetime] = None
    proxy: Optional[str] = None
    session: Any = None


@dataclass
class Product:
    id: Optional[str] = None
    title: str = ""
    description: str = ""
    price: float = 0.0
    original_price: Optional[float] = None
    images: list[str] = field(default_factory=list)
    category: str = ""
    tags: list[str] = field(default_factory=list)
    location: str = ""
    freight: str = "包邮"
    condition: str = "全新"
    account: Optional[str] = None
    status: TaskStatus = TaskStatus.PENDING
    error_message: Optional[str] = None
    publish_url: Optional[str] = None


@dataclass
class Task:
    id: str
    name: str
    status: TaskStatus = TaskStatus.PENDING
    progress: float = 0.0
    total: int = 0
    current: int = 0
    message: str = ""
    error: Optional[str] = None
    created_at: datetime = field(default_factory=datetime.now)
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    account: Optional[str] = None

    def update(self, current: int, total: int = None, message: str = ""):
        if total:
            self.total = total
        self.current = current
        if self.total > 0:
            self.progress = (current / self.total) * 100
        self.message = message
        if self.status == TaskStatus.PENDING:
            self.status = TaskStatus.RUNNING
            self.started_at = datetime.now()

    def complete(self, success: bool = True, error: str = None):
        self.progress = 100.0
        self.current = self.total
        self.status = TaskStatus.SUCCESS if success else TaskStatus.FAILED
        self.error = error
        self.completed_at = datetime.now()


@dataclass
class CaptchaChallenge:
    id: str
    task_id: str
    image_url: Optional[str] = None
    image_data: Optional[bytes] = None
    challenge_type: str = "hcaptcha"
    coordinates: list[tuple[int, int]] = field(default_factory=list)
    solved: bool = False
    error: Optional[str] = None


@dataclass
class LogEntry:
    timestamp: datetime
    level: str
    message: str
    task_id: Optional[str] = None
    account: Optional[str] = None


class NotificationType(Enum):
    SUCCESS = "success"
    ERROR = "error"
    WARNING = "warning"
    INFO = "info"
    CAPTCHA_NEEDED = "captcha_needed"


@dataclass
class Notification:
    type: NotificationType
    title: str
    message: str
    task_id: Optional[str] = None
    account: Optional[str] = None
    timestamp: datetime = field(default_factory=datetime.now)
    image_url: Optional[str] = None
