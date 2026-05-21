from __future__ import annotations
import asyncio
import base64
import io
import random
import time
from pathlib import Path
from typing import Optional
from collections import deque
from dataclasses import dataclass, field
from loguru import logger
import httpx
import numpy as np
from tenacity import retry, stop_after_attempt, wait_exponential, retry_if_exception_type

from ..config import CaptchaConfig
from ..models import CaptchaChallenge


class CircuitBreakerError(Exception):
    """熔断器打开时抛出的异常"""
    pass


@dataclass
class CircuitBreaker:
    """熔断器模式 - 防止连续失败导致资源耗尽"""
    failure_threshold: int = 5
    recovery_timeout: float = 30.0
    half_open_max_calls: int = 2

    _failures: int = 0
    _last_failure_time: float = 0.0
    _half_open_calls: int = 0
    _state: str = "closed"  # closed, open, half_open

    def record_success(self):
        self._failures = 0
        self._half_open_calls = 0
        if self._state != "closed":
            logger.info(f"熔断器状态变更: {self._state} -> closed")
        self._state = "closed"

    def record_failure(self):
        self._failures += 1
        self._last_failure_time = time.time()

        if self._state == "half_open":
            self._state = "open"
            logger.warning(f"熔断器打开 - 半开状态下失败，将冷却 {self.recovery_timeout} 秒")
        elif self._failures >= self.failure_threshold and self._state == "closed":
            self._state = "open"
            logger.warning(f"熔断器打开 - 连续失败 {self._failures} 次，将冷却 {self.recovery_timeout} 秒")

    def allow_request(self) -> bool:
        if self._state == "closed":
            return True

        if self._state == "open":
            if time.time() - self._last_failure_time >= self.recovery_timeout:
                self._state = "half_open"
                self._half_open_calls = 0
                logger.info(f"熔断器进入半开状态 - 尝试恢复")
                return True
            return False

        if self._state == "half_open":
            if self._half_open_calls < self.half_open_max_calls:
                self._half_open_calls += 1
                return True
            return False

        return True

    @property
    def state(self) -> str:
        return self._state


class CaptchaSolver:
    def __init__(self, config: CaptchaConfig):
        self.config = config
        self._client: Optional[httpx.AsyncClient] = None
        self._challenges: dict[str, CaptchaChallenge] = {}
        self._output_dir = Path("./captcha_images")
        self._output_dir.mkdir(parents=True, exist_ok=True)

        self._circuit_breaker = CircuitBreaker(
            failure_threshold=config.max_retries * 2,
            recovery_timeout=30.0,
            half_open_max_calls=2,
        )

        self._semaphore = asyncio.Semaphore(3)

        self._active_tasks: dict[str, asyncio.Task] = {}
        self._task_start_times: dict[str, float] = {}

        self._max_total_time = config.timeout * 3 + 10

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(
                    connect=self.config.timeout,
                    read=self.config.timeout * 2,
                    write=self.config.timeout,
                    pool=self.config.timeout,
                ),
                limits=httpx.Limits(
                    max_connections=10,
                    max_keepalive_connections=5,
                    keepalive_expiry=30.0,
                ),
                headers={
                    "User-Agent": "CaptchaSolver/1.0",
                    "Accept": "application/json",
                    "Connection": "keep-alive",
                },
                transport=httpx.AsyncHTTPTransport(
                    retries=0,
                ),
            )
        return self._client

    async def solve_hcaptcha(
        self,
        task_id: str,
        account: str,
        image_data: Optional[bytes] = None,
        image_url: Optional[str] = None,
    ) -> bool:
        challenge_id = f"{task_id}_{random.randint(1000, 9999)}"
        challenge = CaptchaChallenge(
            id=challenge_id,
            task_id=task_id,
            image_url=image_url,
            image_data=image_data,
            challenge_type="hcaptcha",
        )
        self._challenges[challenge_id] = challenge

        start_time = time.time()
        logger.info(f"[{challenge_id}] 开始处理验证码，账号: {account}")

        try:
            result = await asyncio.wait_for(
                self._solve_internal(challenge, account, start_time),
                timeout=self._max_total_time,
            )
            self._circuit_breaker.record_success()
            return result

        except asyncio.TimeoutError:
            elapsed = time.time() - start_time
            error_msg = f"验证码处理总超时 ({elapsed:.1f}s > {self._max_total_time}s)"
            challenge.solved = False
            challenge.error = error_msg
            logger.error(f"[{challenge_id}] {error_msg}")
            self._circuit_breaker.record_failure()
            raise TimeoutError(error_msg)

        except Exception as e:
            challenge.solved = False
            challenge.error = str(e)
            logger.error(f"[{challenge_id}] 识别失败: {e}")
            self._circuit_breaker.record_failure()
            raise

        finally:
            self._challenges.pop(challenge_id, None)
            elapsed = time.time() - start_time
            logger.debug(f"[{challenge_id}] 验证码处理结束，耗时: {elapsed:.2f}s")

    async def _solve_internal(
        self,
        challenge: CaptchaChallenge,
        account: str,
        start_time: float,
    ) -> bool:
        if not self._circuit_breaker.allow_request():
            raise CircuitBreakerError(
                f"熔断器已{self._circuit_breaker.state}，暂时拒绝请求"
            )

        async with self._semaphore:
            if not challenge.image_data and challenge.image_url:
                remaining_time = self._max_total_time - (time.time() - start_time)
                challenge.image_data = await asyncio.wait_for(
                    self._download_image(challenge.image_url),
                    timeout=min(remaining_time, self.config.timeout),
                )

            if not challenge.image_data:
                raise Exception("没有可用的验证码图片数据")

            self._save_image(challenge)

            tiles = await self._slice_image(challenge.image_data)

            remaining_time = self._max_total_time - (time.time() - start_time)
            if remaining_time <= 0:
                raise TimeoutError("剩余时间不足，无法调用 OCR API")

            coordinates = await asyncio.wait_for(
                self._send_to_ocr_api_safe(tiles, challenge),
                timeout=min(remaining_time, self.config.timeout * 2),
            )

            if not coordinates:
                raise Exception("验证码识别失败，未获得坐标")

            challenge.coordinates = coordinates
            challenge.solved = True

            remaining_time = self._max_total_time - (time.time() - start_time)
            if remaining_time > 0:
                await asyncio.wait_for(
                    self._simulate_clicks(challenge, account),
                    timeout=min(remaining_time, 10.0),
                )
            else:
                logger.warning(f"[{challenge.id}] 剩余时间不足，跳过点击模拟")

            logger.info(
                f"[{challenge.id}] 识别成功，获得 {len(coordinates)} 个坐标，"
                f"总耗时: {time.time() - start_time:.2f}s"
            )
            return True

    async def _download_image(self, image_url: str) -> bytes:
        logger.debug(f"下载验证码图片: {image_url}")
        client = await self._get_client()

        try:
            response = await client.get(image_url)
            response.raise_for_status()
            return response.content
        except httpx.TimeoutException as e:
            logger.error(f"下载验证码图片超时: {e}")
            raise
        except httpx.HTTPError as e:
            logger.error(f"下载验证码图片失败: {e}")
            raise

    def _save_image(self, challenge: CaptchaChallenge):
        if not challenge.image_data:
            return
        file_path = self._output_dir / f"captcha_{challenge.id}.png"
        try:
            with open(file_path, "wb") as f:
                f.write(challenge.image_data)
            logger.debug(f"验证码图片已保存: {file_path}")
        except Exception as e:
            logger.warning(f"保存验证码图片失败: {e}")

    async def _slice_image(self, image_data: bytes, grid_size: tuple[int, int] = (3, 3)) -> list[bytes]:
        try:
            import cv2

            nparr = np.frombuffer(image_data, np.uint8)
            img = cv2.imdecode(nparr, cv2.IMREAD_COLOR)

            if img is None:
                logger.warning("OpenCV 解码失败，返回原图")
                return [image_data]

            h, w = img.shape[:2]
            rows, cols = grid_size
            tile_h, tile_w = h // rows, w // cols

            tiles = []
            for r in range(rows):
                for c in range(cols):
                    tile = img[r * tile_h:(r + 1) * tile_h, c * tile_w:(c + 1) * tile_w]
                    _, encoded = cv2.imencode(".png", tile)
                    tiles.append(encoded.tobytes())

            logger.debug(f"图片已切片为 {len(tiles)} 个 {tile_w}x{tile_h} 的小块")
            return tiles

        except ImportError:
            logger.warning("OpenCV 不可用，无法切片图片")
            return [image_data]
        except Exception as e:
            logger.error(f"图片切片失败: {e}")
            return [image_data]

    async def _send_to_ocr_api_safe(
        self,
        tiles: list[bytes],
        challenge: CaptchaChallenge,
    ) -> list[tuple[int, int]]:
        last_error = None

        for attempt in range(self.config.max_retries):
            if not self._circuit_breaker.allow_request():
                raise CircuitBreakerError(
                    f"熔断器已{self._circuit_breaker.state}，第 {attempt + 1} 次重试被拒绝"
                )

            try:
                return await self._send_to_ocr_api_single(tiles, challenge)
            except (httpx.TimeoutException, httpx.ConnectError, httpx.ReadError) as e:
                last_error = e
                wait_time = min(2 ** attempt * 0.5, 10.0)
                logger.warning(
                    f"[{challenge.id}] OCR API 请求失败 (尝试 {attempt + 1}/{self.config.max_retries}): {e}, "
                    f"{wait_time:.1f}s 后重试"
                )
                self._circuit_breaker.record_failure()
                await asyncio.sleep(wait_time)
            except Exception as e:
                last_error = e
                logger.error(f"[{challenge.id}] OCR API 非网络错误: {e}")
                raise

        raise Exception(f"OCR API 连续 {self.config.max_retries} 次失败: {last_error}")

    async def _send_to_ocr_api_single(
        self,
        tiles: list[bytes],
        challenge: CaptchaChallenge,
    ) -> list[tuple[int, int]]:
        client = await self._get_client()

        encoded_tiles = [base64.b64encode(tile).decode("utf-8") for tile in tiles]

        payload = {
            "challenge_id": challenge.id,
            "type": challenge.challenge_type,
            "images": encoded_tiles,
            "grid_size": [3, 3],
        }

        if self.config.api_key:
            payload["api_key"] = self.config.api_key

        logger.debug(f"[{challenge.id}] 发送验证码到 API: {self.config.api_endpoint}")

        response = await client.post(
            self.config.api_endpoint,
            json=payload,
        )
        response.raise_for_status()
        result = response.json()

        if result.get("success"):
            coordinates = result.get("coordinates", [])
            return [(int(x), int(y)) for x, y in coordinates]
        else:
            error = result.get("error", "Unknown error")
            raise Exception(f"OCR API 返回错误: {error}")

    async def _simulate_clicks(
        self,
        challenge: CaptchaChallenge,
        account: str,
    ):
        for idx, (x, y) in enumerate(challenge.coordinates):
            delay = random.uniform(0.3, 0.8)
            await asyncio.sleep(delay)
            logger.debug(
                f"[{challenge.id}] [{account}] 模拟点击 #{idx+1}: ({x}, {y}), 延迟 {delay:.2f}s"
            )

        await asyncio.sleep(random.uniform(0.5, 1.5))
        logger.debug(f"[{challenge.id}] [{account}] 验证码点击序列完成")

    def get_health_status(self) -> dict:
        return {
            "circuit_breaker_state": self._circuit_breaker.state,
            "active_challenges": len(self._challenges),
            "semaphore_available": self._semaphore._value,
        }

    async def force_cleanup(self):
        for challenge_id, task in list(self._active_tasks.items()):
            if not task.done():
                logger.warning(f"强制取消挂起的验证码任务: {challenge_id}")
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

        self._challenges.clear()
        self._active_tasks.clear()
        self._task_start_times.clear()

    async def shutdown(self):
        await self.force_cleanup()

        if self._client:
            try:
                await asyncio.wait_for(self._client.aclose(), timeout=5.0)
            except Exception as e:
                logger.warning(f"关闭 HTTP 客户端时出错: {e}")
            self._client = None

        logger.info("CaptchaSolver 已关闭")

    def get_challenge(self, challenge_id: str) -> Optional[CaptchaChallenge]:
        return self._challenges.get(challenge_id)
