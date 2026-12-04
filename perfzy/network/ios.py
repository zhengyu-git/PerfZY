"""Confirmed, connection-scoped iOS network presets through Instruments."""
from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack, asynccontextmanager
import threading
from typing import Any


NETWORK_CONDITION = "SlowNetworkCondition"
SCOPE = "整台 iOS 设备"


@asynccontextmanager
async def _connection(udid: str):
    try:
        from tools.ios_bridge import developer_provider
        from pymobiledevice3.services.dvt.instruments.condition_inducer import ConditionInducer
        from pymobiledevice3.services.dvt.instruments.dvt_provider import DvtProvider
    except ImportError as error:
        raise RuntimeError("iOS 弱网缺少兼容的 pymobiledevice3 开发者服务依赖") from error
    async with developer_provider(udid) as provider:
        async with DvtProvider(provider) as dvt, ConditionInducer(dvt) as condition:
            yield condition


class IosBackend:
    """Synchronous worker API with a persistent private asyncio loop.

    Only profiles returned by the device's SlowNetworkCondition are accepted.
    DVT disconnect releases this connection's condition if normal cleanup fails.
    """

    def __init__(self, config: dict):
        self.udid = str(config.get("serial") or config.get("device_id") or "").removeprefix("ios:").strip()
        if not self.udid:
            raise ValueError("请先选择 iOS 设备")
        self.timeout = max(1.0, min(120.0, float(config.get("timeout_seconds", 30))))
        self._lock = threading.RLock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._stop_requested = threading.Event()
        self._stack: AsyncExitStack | None = None
        self._condition: Any = None
        self._owned_id = ""
        self._pending_id = ""

    def _start_loop(self) -> None:
        if self._loop is not None:
            return
        ready = threading.Event()
        errors = []
        self._stop_requested.clear()

        def run() -> None:
            try:
                loop = asyncio.new_event_loop()
            except Exception as error:
                errors.append(error)
                ready.set()
                return
            asyncio.set_event_loop(loop)
            self._loop = loop
            ready.set()
            try:
                if not self._stop_requested.is_set():
                    loop.run_forever()
            finally:
                tasks = asyncio.all_tasks(loop)
                for task in tasks:
                    task.cancel()
                loop.run_until_complete(asyncio.gather(*tasks, return_exceptions=True))
                loop.run_until_complete(loop.shutdown_asyncgens())
                loop.close()

        self._thread = threading.Thread(target=run, name="PerfZY-iOS-network", daemon=True)
        self._thread.start()
        if not ready.wait(3):
            raise RuntimeError("iOS 弱网控制线程启动超时")
        if errors:
            raise RuntimeError(f"iOS 异步连接初始化失败：{errors[0]}") from errors[0]

    def _stop_loop(self) -> None:
        self._stop_requested.set()
        if self._loop is not None and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._loop.stop)
        if self._thread is not None:
            self._thread.join(3)
            if self._thread.is_alive():
                raise RuntimeError("iOS 控制连接仍在退出，请等待后重试")
        self._loop = None
        self._thread = None

    def _run(self, operation, action: str):
        try:
            self._start_loop()
        except Exception:
            operation.close()
            raise
        future = asyncio.run_coroutine_threadsafe(
            asyncio.wait_for(operation, self.timeout), self._loop)
        try:
            return future.result(timeout=self.timeout + 2)
        except TimeoutError as error:
            future.cancel()
            raise RuntimeError(f"iOS {action}超时，请检查 USB 连接、开发者模式和开发者服务") from error
        except Exception as error:
            raise RuntimeError(f"iOS {action}失败：{error}") from error

    @staticmethod
    async def _groups(condition) -> list[dict]:
        groups = await condition.list()
        if not isinstance(groups, list) or any(not isinstance(group, dict) for group in groups):
            raise RuntimeError("设备返回的网络条件列表格式无效")
        if sum(group.get("identifier") == NETWORK_CONDITION for group in groups) != 1:
            raise RuntimeError("设备未返回唯一的网络条件状态，无法确认弱网是否生效")
        for group in groups:
            if not isinstance(group.get("isActive"), bool):
                raise RuntimeError("设备未返回条件启用状态，无法确认安全切换")
            if group["isActive"] and not isinstance(group.get("activeProfile"), str):
                raise RuntimeError("设备未返回正在使用的条件编号")
        return groups

    @staticmethod
    def _profiles(groups: list[dict]) -> list[dict]:
        profiles = []
        for group in groups:
            if group.get("identifier") != NETWORK_CONDITION:
                continue
            for profile in group.get("profiles") or []:
                if isinstance(profile, dict) and isinstance(profile.get("identifier"), str):
                    identifier = profile["identifier"]
                    if identifier:
                        profiles.append({"id": identifier, "name": str(profile.get("name") or identifier),
                                         "description": str(profile.get("description") or "")})
        return profiles

    def _guard(self, groups: list[dict]) -> None:
        allowed = {value for value in (self._owned_id, self._pending_id) if value}
        for group in groups:
            if not group["isActive"]:
                continue
            if group.get("identifier") != NETWORK_CONDITION or group.get("activeProfile") not in allowed:
                name = group.get("name") or group.get("identifier") or "未知条件"
                raise RuntimeError(f"设备已有其他工具启用的条件（{name}），请先在原工具中恢复")

    @staticmethod
    def _state(groups: list[dict]) -> dict:
        active = next((group for group in groups
                       if group.get("identifier") == NETWORK_CONDITION and group["isActive"]), None)
        return {"active": active is not None, "native_id": active["activeProfile"] if active else "",
                "verified": True, "scope": SCOPE, "backend": "ios"}

    def probe(self) -> dict:
        with self._lock:
            try:
                return self._run(self._probe(), "读取网络预设")
            finally:
                if self._stack is None:
                    self._stop_loop()

    async def _probe(self) -> dict:
        if self._condition is None:
            async with _connection(self.udid) as condition:
                groups = await self._groups(condition)
        else:
            groups = await self._groups(self._condition)
        profiles = self._profiles(groups)
        reason = "" if profiles else "设备未提供网络条件预设"
        try:
            self._guard(groups)
        except RuntimeError as error:
            reason = str(error)
        return {"profiles": profiles, "scope": SCOPE, "backend": "ios", "ready": not reason,
                "available": bool(profiles), "blocked_reason": reason, "custom_parameters": False,
                **self._state(groups)}

    def open(self) -> dict:
        with self._lock:
            try:
                return self._run(self._open(), "连接弱网服务")
            except Exception:
                if self._stack is None:
                    self._stop_loop()
                raise

    async def _open(self) -> dict:
        if self._condition is not None:
            return await self._snapshot()
        stack = AsyncExitStack()
        try:
            condition = await stack.enter_async_context(_connection(self.udid))
            groups = await self._groups(condition)
            self._guard(groups)
            if not self._profiles(groups):
                raise RuntimeError("设备未提供网络条件预设")
        except BaseException:
            await stack.aclose()
            raise
        self._stack = stack
        self._condition = condition
        return self._state(groups)

    def apply(self, profile: dict) -> dict:
        native_id = profile.get("native_id", "")
        if not isinstance(native_id, str):
            raise ValueError("iOS 网络预设编号格式无效")
        with self._lock:
            return self._run(self._apply(native_id), "切换网络预设")

    async def _confirmed(self, native_id: str) -> dict:
        for attempt in range(3):
            groups = await self._groups(self._condition)
            self._guard(groups)
            state = self._state(groups)
            if state["native_id"] == native_id:
                return state
            if attempt < 2:
                await asyncio.sleep(0.1)
        raise RuntimeError("设备尚未确认所请求的网络状态")

    async def _apply(self, native_id: str) -> dict:
        if self._condition is None:
            raise RuntimeError("请先连接 iOS 弱网服务")
        groups = await self._groups(self._condition)
        self._guard(groups)
        if not native_id:
            return await self._restore(groups)
        if native_id not in {profile["id"] for profile in self._profiles(groups)}:
            raise RuntimeError("该网络预设不在当前设备提供的列表中，请刷新后重新选择")
        self._pending_id = native_id
        try:
            await self._condition.set(native_id)
            state = await self._confirmed(native_id)
        except BaseException:
            # A failed reply can follow a successful device mutation. Recover only
            # when read-back identifies one of this connection's attempted IDs.
            try:
                await self._restore(await self._groups(self._condition))
            except Exception:
                pass  # close() retries recovery before disconnecting the provider.
            raise
        self._owned_id = native_id
        self._pending_id = ""
        return state

    async def _restore(self, groups: list[dict]) -> dict:
        self._guard(groups)
        if self._state(groups)["active"]:
            await self._condition.clear()
            state = await self._confirmed("")
        else:
            state = self._state(groups)
        self._owned_id = ""
        self._pending_id = ""
        return state

    def snapshot(self) -> dict:
        with self._lock:
            return self._run(self._snapshot(), "核验网络状态")

    async def _snapshot(self) -> dict:
        if self._condition is None:
            raise RuntimeError("iOS 弱网服务尚未连接")
        groups = await self._groups(self._condition)
        self._guard(groups)
        state = self._state(groups)
        if self._owned_id and state["native_id"] != self._owned_id:
            raise RuntimeError("iOS 弱网条件已被系统或其他工具关闭")
        return state

    def close(self) -> None:
        with self._lock:
            try:
                if self._stack is not None:
                    self._run(self._close(), "恢复网络")
            finally:
                self._stop_loop()

    async def _close(self) -> None:
        stack = self._stack
        try:
            if self._condition is not None and (self._owned_id or self._pending_id):
                await self._restore(await self._groups(self._condition))
        finally:
            try:
                if stack is not None:
                    await stack.aclose()
            finally:
                self._stack = None
                self._condition = None
                self._owned_id = ""
                self._pending_id = ""
