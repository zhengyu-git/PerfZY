"""Own one Android USB VPN relay and restore only resources created by it."""
from __future__ import annotations

from collections import deque
import ipaddress
import os
from pathlib import Path
import re
import socket
import subprocess
import threading
import time

import psutil

from perfzy.runtime_paths import RESOURCE_ROOT, find_tool


PACKAGE = "com.genymobile.gnirehtet"
MAPPING = "localabstract:gnirehtet"
WARNING = "作用于所选手机的 IPv4 TCP/UDP 流量。手机使用电脑网络，首次使用需在手机允许 VPN。"


class AndroidRelay:
    def __init__(self, config: dict, stop_event: threading.Event | None = None):
        self.config = dict(config)
        self._recovery_callback = self.config.pop("recovery_callback", None)
        if self._recovery_callback is not None and not callable(self._recovery_callback):
            raise ValueError("Android 恢复记录回调无效。")
        self.serial = str(config.get("serial") or config.get("device_id") or "").removeprefix("android:")
        if not self.serial or any(char.isspace() or ord(char) < 32 for char in self.serial):
            raise ValueError("请选择有效的 Android 设备。")
        dns = str(config.get("dns") or "223.5.5.5")
        self.dns = ",".join(str(ipaddress.IPv4Address(value.strip())) for value in dns.split(","))
        self.stop_event = stop_event if stop_event is not None else threading.Event()
        self.adb = find_tool("adb") or ""
        tool_root = RESOURCE_ROOT / "tools" / "gnirehtet"
        self.executable = str(tool_root / "gnirehtet.exe")
        self.apk = str(tool_root / "gnirehtet.apk")
        self._environment = dict(os.environ, ADB=self.adb, GNIREHTET_APK=self.apk)
        self._relay = None
        self._reader = None
        self._log = deque(maxlen=12)
        self._lock = threading.RLock()
        self._port = 0
        self._created_at = 0.0
        self._owns_mapping = False
        self._vpn_requested = False
        self._active = False
        self._state = "尚未连接"
        self._error = ""

    def _run(self, command: list[str], timeout: float = 8) -> str:
        result = subprocess.run(
            command, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout, env=self._environment,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if result.returncode:
            detail = (result.stderr or result.stdout or f"退出码 {result.returncode}").strip()
            raise RuntimeError(detail[-600:])
        output = result.stdout.strip()
        if re.search(r"^(?:Error|Exception|SecurityException):", output, re.MULTILINE):
            raise RuntimeError(output[-600:])
        return output

    def _adb(self, *arguments: str, timeout: float = 8) -> str:
        return self._run([self.adb, "-s", self.serial, *arguments], timeout)

    def probe(self) -> dict:
        dependencies = {
            "adb": bool(self.adb and Path(self.adb).is_file()),
            "gnirehtet": Path(self.executable).is_file(),
            "apk": Path(self.apk).is_file(),
        }
        issues = [f"缺少 {name}" for name, available in dependencies.items() if not available]
        device = "未检测"
        if dependencies["adb"]:
            try:
                device = self._adb("get-state")
                if device != "device":
                    issues.append("设备未连接或尚未允许 USB 调试。")
            except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
                device = "不可用"
                issues.append(str(error))
        return {
            "ready": not issues, "available": not issues, **dependencies,
            "serial": self.serial, "device": device, "issues": issues,
            "scope": "所选手机 · IPv4 TCP/UDP", "warning": WARNING,
        }

    def _mapping_target(self) -> str | None:
        for line in self._adb("reverse", "--list").splitlines():
            columns = line.split()
            if len(columns) >= 2 and columns[-2] == MAPPING:
                return columns[-1]
        return None

    def _vpn_service_running(self) -> bool:
        output = self._adb("shell", "dumpsys", "activity", "services", PACKAGE)
        return bool(re.search(r"ServiceRecord\{[^\n]*com\.genymobile\.gnirehtet/", output))

    def _check_existing_vpn(self) -> None:
        always_on = self._adb("shell", "settings", "get", "secure", "always_on_vpn_app")
        if always_on not in ("", "null", "None"):
            raise RuntimeError("手机已配置始终开启的 VPN，请在手机关闭后重试。")
        if self._vpn_service_running():
            raise RuntimeError("手机已有 Gnirehtet 会话，请先结束该会话。")
        connectivity = self._adb("shell", "dumpsys", "connectivity")
        # NetworkAgentInfo and Transports are the active network descriptions.
        # Do not interpret historical Vpn event-log entries as a running VPN.
        if re.search(r"(?:NetworkAgentInfo[^\n]*\bVPN\b|Transports:\s*[^\n]*\bVPN\b)", connectivity):
            raise RuntimeError("手机正在使用其他 VPN，请先在手机断开后重试。")
        interfaces = self._adb("shell", "ip", "-o", "link", "show")
        if re.search(r"^\d+:\s+(?:tun|ppp|ipsec)[\w.-]*(?:@[^:]+)?:", interfaces, re.MULTILINE):
            raise RuntimeError("手机已有 VPN 网络接口，请先在手机断开后重试。")

    def _relay_connections(self):
        if self._relay is None or self._relay.poll() is not None:
            return []
        return psutil.Process(self._relay.pid).net_connections(kind="tcp")

    def _connected(self) -> bool:
        for connection in self._relay_connections():
            if (connection.status == psutil.CONN_ESTABLISHED and connection.laddr
                    and connection.laddr.port == self._port and connection.raddr
                    and ipaddress.ip_address(connection.raddr.ip).is_loopback):
                return True
        return False

    def _read_log(self) -> None:
        try:
            for line in self._relay.stdout:
                self._log.append(line.strip())
        except (OSError, ValueError):
            return

    def _check_cancelled(self) -> None:
        if self.stop_event.is_set():
            raise InterruptedError("已取消 Android 弱网连接。")

    def _publish_recovery(self) -> None:
        if self._recovery_callback is not None:
            self._recovery_callback(self.snapshot()["recovery"])

    def _wait_for_relay(self) -> None:
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            self._check_cancelled()
            if self._relay.poll() is not None:
                raise RuntimeError("Android 网络转发程序启动失败。" + " ".join(self._log)[-400:])
            if any(row.status == psutil.CONN_LISTEN and row.laddr.port == self._port
                   for row in self._relay_connections()):
                return
            self.stop_event.wait(0.1)
        raise TimeoutError("Android 网络转发程序未开始监听。")

    def open(self) -> int:
        if self._relay is not None or self._owns_mapping or self._vpn_requested:
            raise RuntimeError("请先恢复上一次 Android 弱网会话。")
        self._check_cancelled()
        check = self.probe()
        if not check["ready"]:
            raise RuntimeError("；".join(check["issues"]))
        if self._mapping_target() is not None:
            raise RuntimeError("此手机已有 Gnirehtet 转发映射，请先结束已有会话。")
        self._check_existing_vpn()
        self._check_cancelled()
        self._error = ""
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as reservation:
                reservation.bind(("127.0.0.1", 0))
                self._port = reservation.getsockname()[1]
            self._state = "正在启动 USB 网络转发"
            self._relay = subprocess.Popen(
                [self.executable, "relay", "-p", str(self._port)],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                encoding="utf-8", errors="replace", env=self._environment,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            self._created_at = psutil.Process(self._relay.pid).create_time()
            self._publish_recovery()
            self._reader = threading.Thread(target=self._read_log, daemon=True, name="PerfZY-AndroidRelay")
            self._reader.start()
            self._wait_for_relay()
            self._check_cancelled()
            # --no-rebind rejects a mapping created by another tool since preflight.
            # Journal before mutation so interrupted starts can still be recovered.
            with self._lock:
                self._owns_mapping = True
            self._publish_recovery()
            self._adb("reverse", "--no-rebind", MAPPING, f"tcp:{self._port}")
            if self._mapping_target() != f"tcp:{self._port}":
                raise RuntimeError("手机 USB 网络转发映射校验失败。")
            self._check_existing_vpn()
            self._check_cancelled()
            with self._lock:
                self._vpn_requested = True
                self._state = "等待手机允许 VPN"
            self._publish_recovery()
            self._run([self.executable, "start", self.serial, "-p", str(self._port), "-d", self.dns], timeout=35)
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                self._check_cancelled()
                if self._relay.poll() is not None:
                    raise RuntimeError("Android 网络转发程序已退出。")
                if self._connected() and self._vpn_service_running():
                    if self._mapping_target() != f"tcp:{self._port}":
                        raise RuntimeError("手机网络转发映射已被其他程序修改。")
                    self._active = True
                    self._state = "USB VPN 已连接"
                    return self._relay.pid
                self.stop_event.wait(0.2)
            raise TimeoutError("60 秒内未建立手机 VPN，请解锁手机并允许 VPN 后重试。")
        except Exception as error:
            self._error = str(error)
            try:
                self.close()
            except Exception as cleanup_error:
                raise RuntimeError(f"{error} 恢复未完成：{cleanup_error}") from error
            raise

    def poll(self) -> dict:
        """Check the owned relay connection outside the lightweight journal read."""
        if self._active:
            try:
                if not self._connected():
                    self._active = False
                    self._state = "USB VPN 已断开，等待恢复网络"
            except (psutil.Error, OSError) as error:
                self._active = False
                self._state = "无法确认 USB VPN 连接"
                self._error = str(error)
        return self.snapshot()

    def snapshot(self) -> dict:
        with self._lock:
            recovery = {}
            if self._port and (self._owns_mapping or self._vpn_requested or self._relay is not None):
                recovery = {
                    "owner": "PerfZY", "backend": "android_gnirehtet", "serial": self.serial,
                    "port": self._port, "mapping": MAPPING, "mapping_created": self._owns_mapping,
                    "vpn_started": self._vpn_requested,
                    "relay_pid": self._relay.pid if self._relay is not None else 0,
                    "relay_create_time": self._created_at,
                }
            return {
                "active": self._active, "scope": "所选手机 · IPv4 TCP/UDP",
                "connection": self._state, "warning": WARNING, "error": self._error,
                "port": self._port, "relay_pid": self._relay.pid if self._relay is not None else 0,
                "serial": self.serial, "dns": self.dns, "recovery": recovery,
            }

    def _stop_owned_phone(self) -> None:
        target = self._mapping_target()
        if target is not None and target != f"tcp:{self._port}":
            raise RuntimeError("手机转发映射已改属其他会话，已保留恢复记录。")
        if self._vpn_requested:
            # A force-stop also closes a still-pending permission activity, so a late
            # tap on Allow cannot restart the tunnel after cancellation.
            try:
                self._run([self.executable, "stop", self.serial], timeout=8)
            except (OSError, RuntimeError, subprocess.TimeoutExpired):
                pass  # The scoped force-stop below remains available if the CLI fails.
            self._adb("shell", "am", "force-stop", PACKAGE)
            if self._vpn_service_running():
                raise RuntimeError("手机 VPN 服务仍在运行，请在手机断开 Gnirehtet。")
            self._vpn_requested = False
        if self._owns_mapping:
            if self._mapping_target() == f"tcp:{self._port}":
                self._adb("reverse", "--remove", MAPPING)
            if self._mapping_target() == f"tcp:{self._port}":
                raise RuntimeError("手机 USB 网络映射尚未移除。")
            self._owns_mapping = False

    def close(self) -> None:
        errors = []
        self._active = False
        if self._owns_mapping or self._vpn_requested:
            try:
                self._stop_owned_phone()
            except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
                errors.append(str(error))
        if self._relay is not None:
            try:
                if self._relay.poll() is None:
                    self._relay.terminate()
                    try:
                        self._relay.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        self._relay.kill()
                        self._relay.wait(timeout=3)
                if self._reader is not None:
                    self._reader.join(timeout=1)
                self._relay.stdout.close()
                self._relay = None
            except (OSError, subprocess.TimeoutExpired) as error:
                errors.append(str(error))
        try:
            self._publish_recovery()
        except Exception as error:
            errors.append(f"恢复记录保存失败：{error}")
        if errors:
            self._state = "网络恢复未完成"
            self._error = "；".join(errors)
            raise RuntimeError(self._error)
        self._state = "网络已恢复"


def recover(config: dict) -> dict:
    """Recover a persisted ownership record, checking mappings and PID identity."""
    record = dict(config.get("recovery", config))
    if record.get("owner") != "PerfZY" or record.get("backend") != "android_gnirehtet":
        raise ValueError("缺少 PerfZY Android 弱网恢复记录。")
    port = record.get("port")
    if isinstance(port, bool) or not isinstance(port, int) or not 0 < port < 65536:
        raise ValueError("Android 弱网恢复端口无效。")
    if record.get("mapping") != MAPPING or not record.get("serial"):
        raise ValueError("Android 弱网恢复记录不完整。")
    relay = AndroidRelay({"serial": record["serial"]})
    relay._port = port
    relay._owns_mapping = bool(record.get("mapping_created"))
    relay._vpn_requested = bool(record.get("vpn_started"))
    errors = []
    try:
        if relay._owns_mapping or relay._vpn_requested:
            relay._stop_owned_phone()
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
        errors.append(str(error))
    pid = record.get("relay_pid")
    created = record.get("relay_create_time")
    if pid and created:
        try:
            process = psutil.Process(int(pid))
            if abs(process.create_time() - float(created)) < 0.001:
                arguments = process.cmdline()
                expected = ["relay", "-p", str(port)]
                if (Path(process.exe()).name.lower() == "gnirehtet.exe"
                        and arguments[1:] == expected):
                    process.terminate()
                    try:
                        process.wait(timeout=3)
                    except psutil.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=3)
        except psutil.NoSuchProcess:
            pass
        except (psutil.Error, ValueError, OSError) as error:
            errors.append(str(error))
    if errors:
        raise RuntimeError("Android 网络恢复未完成：" + "；".join(errors))
    return {"restored": True, "serial": relay.serial, "port": port}
