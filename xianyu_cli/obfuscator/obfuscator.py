from __future__ import annotations
import asyncio
import random
import math
from dataclasses import dataclass
from enum import Enum
from typing import Optional, Callable
from loguru import logger


class ObfuscationEventType(Enum):
    MOUSE_JITTER = "mouse_jitter"
    RANDOM_DELAY = "random_delay"
    SCROLL = "scroll"
    KEY_PRESS = "key_press"
    TAB_SWITCH = "tab_switch"


@dataclass
class ObfuscationEvent:
    type: ObfuscationEventType
    duration: float
    details: str
    timestamp: float

    def to_log_message(self) -> str:
        icon_map = {
            ObfuscationEventType.MOUSE_JITTER: "🖱️",
            ObfuscationEventType.RANDOM_DELAY: "⏳",
            ObfuscationEventType.SCROLL: "📜",
            ObfuscationEventType.KEY_PRESS: "⌨️",
            ObfuscationEventType.TAB_SWITCH: "🔄",
        }
        icon = icon_map.get(self.type, "•")
        return f"{icon} {self.details} ({self.duration:.2f}s)"


class BehaviorObfuscator:
    """
    行为混淆器 - 模拟人类操作行为，防止风控检测

    在每次调用网页接口前，随机执行一系列混淆行为：
    - 鼠标微幅抖动
    - 阶梯式随机延迟 (1s~7s)
    - 随机滚动
    - 模拟按键
    """

    def __init__(
        self,
        enabled: bool = True,
        aggressive_level: int = 2,
        on_event: Optional[Callable[[ObfuscationEvent], None]] = None,
    ):
        self.enabled = enabled
        self.aggressive_level = max(1, min(aggressive_level, 5))
        self.on_event = on_event
        self._event_count = 0

        self._mouse_jitter_config = {
            "min_points": 3 * aggressive_level,
            "max_points": 8 * aggressive_level,
            "min_offset": 2,
            "max_offset": 15,
            "point_delay_min": 0.02,
            "point_delay_max": 0.08,
        }

        self._delay_config = {
            "min_seconds": 1.0,
            "max_seconds": 7.0,
            "stepped": True,
            "step_probability": 0.7,
        }

        self._scroll_config = {
            "probability": 0.3 * aggressive_level / 3,
            "min_scrolls": 1,
            "max_scrolls": 3,
            "scroll_delay_min": 0.3,
            "scroll_delay_max": 0.8,
        }

        self._keypress_config = {
            "probability": 0.2 * aggressive_level / 3,
            "keys": ["Tab", "Escape", "ArrowDown", "ArrowUp", "PageDown", "PageUp"],
            "press_delay_min": 0.05,
            "press_delay_max": 0.2,
        }

    async def before_request(self, request_type: str = "general") -> float:
        """
        在发送请求前执行混淆行为
        返回总耗时（秒）
        """
        if not self.enabled:
            return 0.0

        self._event_count += 1
        total_time = 0.0
        start_time = asyncio.get_event_loop().time()

        try:
            behavior_sequence = self._generate_behavior_sequence(request_type)

            for behavior in behavior_sequence:
                if behavior["type"] == "mouse_jitter":
                    total_time += await self._simulate_mouse_jitter()
                elif behavior["type"] == "delay":
                    total_time += await self._stepped_random_delay(behavior.get("duration"))
                elif behavior["type"] == "scroll":
                    total_time += await self._simulate_scroll()
                elif behavior["type"] == "keypress":
                    total_time += await self._simulate_keypress()

            total_time = asyncio.get_event_loop().time() - start_time
            logger.debug(f"混淆行为执行完成，总耗时: {total_time:.3f}s")

        except Exception as e:
            logger.warning(f"混淆行为执行异常: {e}")

        return total_time

    def _generate_behavior_sequence(self, request_type: str) -> list[dict]:
        """生成混淆行为序列"""
        sequence = []

        base_behaviors = [
            {"type": "delay", "weight": 0.5},
            {"type": "mouse_jitter", "weight": 0.3},
        ]

        if self.aggressive_level >= 2:
            base_behaviors.append({"type": "scroll", "weight": 0.25})
        if self.aggressive_level >= 3:
            base_behaviors.append({"type": "keypress", "weight": 0.15})

        if request_type in ["login", "captcha", "submit"]:
            behavior_count = random.randint(2, 3 + self.aggressive_level)
        else:
            behavior_count = random.randint(1, 2 + self.aggressive_level // 2)

        weights = [b["weight"] for b in base_behaviors]
        total_weight = sum(weights)
        normalized_weights = [w / total_weight for w in weights]

        for _ in range(behavior_count):
            chosen = random.choices(base_behaviors, weights=normalized_weights, k=1)[0]
            sequence.append(chosen.copy())

        random.shuffle(sequence)
        return sequence

    async def _simulate_mouse_jitter(self) -> float:
        """模拟鼠标微幅抖动"""
        cfg = self._mouse_jitter_config
        point_count = random.randint(cfg["min_points"], cfg["max_points"])

        start_x = random.randint(100, 800)
        start_y = random.randint(100, 600)

        for i in range(point_count):
            offset_x = random.randint(cfg["min_offset"], cfg["max_offset"]) * random.choice([-1, 1])
            offset_y = random.randint(cfg["min_offset"], cfg["max_offset"]) * random.choice([-1, 1])

            new_x = start_x + offset_x
            new_y = start_y + offset_y

            delay = random.uniform(cfg["point_delay_min"], cfg["point_delay_max"])
            await asyncio.sleep(delay)

        duration = point_count * (cfg["point_delay_min"] + cfg["point_delay_max"]) / 2

        event = ObfuscationEvent(
            type=ObfuscationEventType.MOUSE_JITTER,
            duration=duration,
            details=f"鼠标微幅抖动 {point_count} 点 ({start_x},{start_y}) → ({new_x},{new_y})",
            timestamp=asyncio.get_event_loop().time(),
        )
        self._emit_event(event)

        return duration

    async def _stepped_random_delay(self, forced_duration: Optional[float] = None) -> float:
        """
        阶梯式随机延迟 (1s~7s)
        不是直接 sleep 整个时间，而是分成多个小步骤，中间穿插微小行为
        """
        if forced_duration is not None:
            duration = forced_duration
        else:
            cfg = self._delay_config
            duration = random.uniform(cfg["min_seconds"], cfg["max_seconds"])

        if self._delay_config["stepped"] and random.random() < self._delay_config["step_probability"]:
            step_count = random.randint(2, 4)
            remaining = duration
            total_slept = 0.0

            for i in range(step_count):
                if i == step_count - 1:
                    step_duration = remaining
                else:
                    max_step = remaining * 0.6
                    step_duration = random.uniform(0.3, max(max_step, 0.5))

                await asyncio.sleep(step_duration)
                total_slept += step_duration
                remaining -= step_duration

                if i < step_count - 1 and random.random() < 0.5:
                    micro_delay = random.uniform(0.05, 0.15)
                    await asyncio.sleep(micro_delay)
                    total_slept += micro_delay
        else:
            await asyncio.sleep(duration)
            total_slept = duration

        event = ObfuscationEvent(
            type=ObfuscationEventType.RANDOM_DELAY,
            duration=total_slept,
            details=f"随机等待 {total_slept:.2f}s",
            timestamp=asyncio.get_event_loop().time(),
        )
        self._emit_event(event)

        return total_slept

    async def _simulate_scroll(self) -> float:
        """模拟随机滚动"""
        cfg = self._scroll_config
        scroll_count = random.randint(cfg["min_scrolls"], cfg["max_scrolls"])

        total_time = 0.0
        for i in range(scroll_count):
            direction = random.choice(["up", "down"])
            scroll_amount = random.randint(50, 300)
            delay = random.uniform(cfg["scroll_delay_min"], cfg["scroll_delay_max"])

            await asyncio.sleep(delay)
            total_time += delay

        event = ObfuscationEvent(
            type=ObfuscationEventType.SCROLL,
            duration=total_time,
            details=f"滚动页面 {scroll_count} 次",
            timestamp=asyncio.get_event_loop().time(),
        )
        self._emit_event(event)

        return total_time

    async def _simulate_keypress(self) -> float:
        """模拟按键"""
        cfg = self._keypress_config
        key = random.choice(cfg["keys"])
        press_delay = random.uniform(cfg["press_delay_min"], cfg["press_delay_max"])

        await asyncio.sleep(press_delay)

        event = ObfuscationEvent(
            type=ObfuscationEventType.KEY_PRESS,
            duration=press_delay,
            details=f"模拟按键 [{key}]",
            timestamp=asyncio.get_event_loop().time(),
        )
        self._emit_event(event)

        return press_delay

    def _emit_event(self, event: ObfuscationEvent):
        if self.on_event:
            try:
                self.on_event(event)
            except Exception as e:
                logger.debug(f"发送混淆事件失败: {e}")

    async def simulate_human_reading(self, min_time: float = 2.0, max_time: float = 5.0) -> float:
        """模拟人类阅读/思考的停顿"""
        if not self.enabled:
            return 0.0

        duration = random.uniform(min_time, max_time)
        await self._stepped_random_delay(duration)
        return duration

    async def simulate_form_filling_pause(self) -> float:
        """模拟填写表单时的思考停顿"""
        if not self.enabled:
            return 0.0

        if random.random() < 0.3:
            pause_time = random.uniform(0.5, 2.0)
            await asyncio.sleep(pause_time)

            event = ObfuscationEvent(
                type=ObfuscationEventType.RANDOM_DELAY,
                duration=pause_time,
                details=f"表单填写停顿 {pause_time:.2f}s",
                timestamp=asyncio.get_event_loop().time(),
            )
            self._emit_event(event)

            return pause_time
        return 0.0

    def get_stats(self) -> dict:
        return {
            "enabled": self.enabled,
            "aggressive_level": self.aggressive_level,
            "events_generated": self._event_count,
        }
