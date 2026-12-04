from __future__ import annotations

from copy import deepcopy
import ipaddress
import math


def direction(delay=0, jitter=0, loss=0, rate=0):
    return dict(delay_ms=delay, jitter_ms=jitter, loss_percent=loss, rate_kbps=rate)


def profile(name, up=None, down=None):
    return dict(name=name, up=up or direction(), down=down or direction(),
                protocol="all", peers=[], native_id="")


PRESETS = [
    dict(id="normal", **profile("正常网络")),
    dict(id="latency", **profile("高延迟 · 双向各 150 ms", direction(150), direction(150))),
    dict(id="jitter", **profile("网络抖动 · 100 ± 50 ms", direction(100, 50), direction(100, 50))),
    dict(id="loss", **profile("随机丢包 · 双向各 5%", direction(loss=5), direction(loss=5))),
    dict(id="limited", **profile("低带宽 · 上行 256 / 下行 1024 Kbps",
                                  direction(80, rate=256), direction(80, rate=1024))),
    dict(id="offline", **profile("断网 · 双向丢包 100%", direction(loss=100), direction(loss=100))),
]


def finite_number(value, label, low, high):
    if isinstance(value, bool):
        raise ValueError(f"{label}需要填写数值")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{label}需要填写数值") from exc
    if not math.isfinite(number) or not low <= number <= high:
        raise ValueError(f"{label}范围为 {low:g}～{high:g}")
    return number


def normalize_profile(value):
    if not isinstance(value, dict):
        raise ValueError("场景格式无效")
    name = str(value.get("name", "")).strip()
    if not name or len(name) > 100:
        raise ValueError("请填写 1～100 字的场景名称")
    result = profile(name)
    for side, title in (("up", "上行"), ("down", "下行")):
        settings = value.get(side, {})
        if not isinstance(settings, dict):
            raise ValueError(f"{title}参数格式无效")
        for key, label, upper in (("delay_ms", "延迟", 10000), ("jitter_ms", "抖动", 10000),
                                  ("loss_percent", "丢包率", 100), ("rate_kbps", "带宽", 10000000)):
            result[side][key] = finite_number(settings.get(key, 0), title + label, 0, upper)
    protocol = value.get("protocol", "all")
    if protocol not in {"all", "tcp", "udp"}:
        raise ValueError("协议仅支持 TCP + UDP、TCP 或 UDP")
    result["protocol"] = protocol
    peers = value.get("peers", [])
    if isinstance(peers, str):
        peers = peers.replace(",", " ").split()
    if not isinstance(peers, list) or len(peers) > 32:
        raise ValueError("远端地址最多填写 32 个 IP 或网段")
    try:
        result["peers"] = [str(ipaddress.ip_network(peer, strict=False)) for peer in peers]
    except ValueError as exc:
        raise ValueError("远端地址请填写 IPv4 / IPv6 地址或 CIDR 网段") from exc
    result["native_id"] = str(value.get("native_id", "")).strip()[:200]
    return result


def normalize_plan(value):
    if not isinstance(value, dict):
        raise ValueError("方案格式无效")
    rows = value.get("stages")
    if not isinstance(rows, list) or not 1 <= len(rows) <= 64:
        raise ValueError("方案需要包含 1～64 个阶段")
    count = finite_number(value.get("repeat", 1), "循环次数", 1, 100)
    if count != int(count):
        raise ValueError("循环次数需要为整数")
    stages = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("阶段格式无效")
        stages.append(dict(profile=normalize_profile(row.get("profile")),
                           seconds=finite_number(row.get("seconds"), "阶段秒数", 0.1, 3600)))
    if sum(row["seconds"] for row in stages) * count > 86400:
        raise ValueError("一次弱网方案总时长最多 24 小时")
    return dict(stages=stages, repeat=int(count))


def validate_platform_plan(plan, platform):
    if platform not in {"windows", "android", "ios"}:
        raise ValueError("请选择 Windows、Android 或 iOS 设备")
    for stage in plan["stages"]:
        value = stage["profile"]
        custom = any(value[side][key] for side in ("up", "down") for key in value[side])
        if platform == "ios" and (custom or value["protocol"] != "all" or value["peers"]):
            raise ValueError("iOS USB 模式请使用设备返回的网络预设；自定义数值无法通过此接口生效")
        if platform != "ios" and value["native_id"]:
            raise ValueError("此阶段是 iOS 设备预设，请更换为当前平台的场景")


def describe_profile(value):
    if value.get("native_id"):
        return f"设备预设 {value['native_id']}"
    parts = []
    for side, title in (("up", "上行"), ("down", "下行")):
        data = value[side]
        rate = f"{data['rate_kbps']:g} Kbps" if data["rate_kbps"] else "不限速"
        parts.append(f"{title} {data['delay_ms']:g}±{data['jitter_ms']:g} ms / "
                     f"丢包 {data['loss_percent']:g}% / {rate}")
    return "；".join(parts)


def default_plan():
    return dict(repeat=1, stages=[dict(profile=deepcopy(PRESETS[0]), seconds=10),
                                 dict(profile=deepcopy(PRESETS[1]), seconds=30),
                                 dict(profile=deepcopy(PRESETS[0]), seconds=10)])
