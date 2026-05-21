from __future__ import annotations
import yaml
from pathlib import Path
from typing import Optional
from dataclasses import dataclass, field


@dataclass
class CaptchaConfig:
    api_endpoint: str = "http://localhost:5000/solve"
    api_key: Optional[str] = None
    timeout: int = 30
    max_retries: int = 3


@dataclass
class TelegramConfig:
    bot_token: str = ""
    channel_id: str = ""
    enabled: bool = False
    notify_on_success: bool = True
    notify_on_error: bool = True
    notify_on_captcha: bool = True


@dataclass
class ScraperConfig:
    headless: bool = True
    user_agent: str = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"
    timeout: int = 30
    max_concurrent_tasks: int = 5
    retry_count: int = 3
    delay_between_requests: tuple[float, float] = (1.0, 3.0)
    screenshot_on_error: bool = True
    cookie_dir: str = "./cookies"
    screenshot_dir: str = "./screenshots"


@dataclass
class ObfuscatorConfig:
    enabled: bool = True
    aggressive_level: int = 2
    min_delay: float = 1.0
    max_delay: float = 7.0


@dataclass
class PriceManagerConfig:
    enabled: bool = True
    strategy_file: str = "./config/price_strategy.yaml"
    adjust_interval_hours: int = 1
    auto_start: bool = True


@dataclass
class AppConfig:
    captcha: CaptchaConfig = field(default_factory=CaptchaConfig)
    telegram: TelegramConfig = field(default_factory=TelegramConfig)
    scraper: ScraperConfig = field(default_factory=ScraperConfig)
    obfuscator: ObfuscatorConfig = field(default_factory=ObfuscatorConfig)
    price_manager: PriceManagerConfig = field(default_factory=PriceManagerConfig)
    accounts_file: str = "./config/accounts.yaml"
    products_file: str = "./config/products.yaml"
    log_file: str = "./logs/xianyu.log"


def load_config(config_path: str = "./config/config.yaml") -> AppConfig:
    path = Path(config_path)
    if not path.exists():
        return AppConfig()

    with open(path, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}

    config = AppConfig()

    if "captcha" in data:
        captcha_data = data["captcha"]
        config.captcha = CaptchaConfig(
            api_endpoint=captcha_data.get("api_endpoint", config.captcha.api_endpoint),
            api_key=captcha_data.get("api_key"),
            timeout=captcha_data.get("timeout", config.captcha.timeout),
            max_retries=captcha_data.get("max_retries", config.captcha.max_retries),
        )

    if "telegram" in data:
        tg_data = data["telegram"]
        config.telegram = TelegramConfig(
            bot_token=tg_data.get("bot_token", ""),
            channel_id=tg_data.get("channel_id", ""),
            enabled=tg_data.get("enabled", False),
            notify_on_success=tg_data.get("notify_on_success", True),
            notify_on_error=tg_data.get("notify_on_error", True),
            notify_on_captcha=tg_data.get("notify_on_captcha", True),
        )

    if "scraper" in data:
        scraper_data = data["scraper"]
        config.scraper = ScraperConfig(
            headless=scraper_data.get("headless", True),
            user_agent=scraper_data.get("user_agent", config.scraper.user_agent),
            timeout=scraper_data.get("timeout", 30),
            max_concurrent_tasks=scraper_data.get("max_concurrent_tasks", 5),
            retry_count=scraper_data.get("retry_count", 3),
            delay_between_requests=tuple(scraper_data.get("delay_between_requests", [1.0, 3.0])),
            screenshot_on_error=scraper_data.get("screenshot_on_error", True),
            cookie_dir=scraper_data.get("cookie_dir", "./cookies"),
            screenshot_dir=scraper_data.get("screenshot_dir", "./screenshots"),
        )

    if "obfuscator" in data:
        obf_data = data["obfuscator"]
        config.obfuscator = ObfuscatorConfig(
            enabled=obf_data.get("enabled", True),
            aggressive_level=obf_data.get("aggressive_level", 2),
            min_delay=float(obf_data.get("min_delay", 1.0)),
            max_delay=float(obf_data.get("max_delay", 7.0)),
        )

    if "price_manager" in data:
        pm_data = data["price_manager"]
        config.price_manager = PriceManagerConfig(
            enabled=pm_data.get("enabled", True),
            strategy_file=pm_data.get("strategy_file", "./config/price_strategy.yaml"),
            adjust_interval_hours=int(pm_data.get("adjust_interval_hours", 1)),
            auto_start=pm_data.get("auto_start", True),
        )

    config.accounts_file = data.get("accounts_file", config.accounts_file)
    config.products_file = data.get("products_file", config.products_file)
    config.log_file = data.get("log_file", config.log_file)

    return config
