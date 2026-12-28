"""Read the signed-in Codex account's included limits, without reading credentials."""

import hashlib
import json
import os
import subprocess
import tempfile
import threading
import time


class LimitError(Exception):
    """The provider did not establish a usable included allowance."""


def cli_environment():
    # The cloud CLI has no use for the local publisher's GitHub credentials.
    return {k: v for k, v in os.environ.items()
            if k.upper() not in {"OPENAI_API_KEY", "CODEX_API_KEY", "GH_TOKEN", "GITHUB_TOKEN",
                                 "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN",
                                 "GH_CONFIG_DIR", "GIT_ASKPASS", "SSH_AUTH_SOCK"}}


def _rpc(proc):
    def send(message):
        proc.stdin.write(json.dumps(message) + "\n")
        proc.stdin.flush()

    def read(number):
        for line in proc.stdout:
            obj = json.loads(line)
            if not isinstance(obj, dict):
                break
            if obj.get("id") != number:
                continue
            if "error" in obj or not isinstance(obj.get("result"), dict):
                break
            return obj["result"]
        raise LimitError("未收到额度回执，请检查 Codex CLI 版本、ChatGPT 登录和网络。")

    send({"method": "initialize", "id": 1, "params": {
        "clientInfo": {"name": "openreset", "title": "OpenReset", "version": "1.0.0"}}})
    read(1)
    send({"method": "initialized"})
    send({"method": "account/rateLimits/read", "id": 2,
          "params": {"excludeResetCreditDetails": True}})
    return read(2)


def read_limits(cli, timeout=20):
    """Private stdio pipe only. Don't log the response or expose the server."""
    try:
        with tempfile.TemporaryDirectory(prefix="openreset-meter-") as cwd:
            with subprocess.Popen(
                [cli, "app-server", "--stdio"], cwd=cwd, env=cli_environment(),
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                text=True, encoding="utf-8",
            ) as proc:
                timer = threading.Timer(timeout, proc.kill)
                timer.daemon = True
                timer.start()
                try:
                    response = _rpc(proc)
                finally:
                    timer.cancel()
                    if proc.poll() is None:
                        proc.terminate()
                    try:
                        proc.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        proc.kill()
    except (OSError, ValueError, subprocess.SubprocessError):
        raise LimitError("无法读取额度。请确认本机已登录 Codex 并能连接账户服务。") from None
    return snapshot(response, int(time.time()))


def snapshot(data, now):
    """Reduce the provider response to a private account tag and quota windows."""
    buckets = data.get("rateLimitsByLimitId")
    limits = buckets.get("codex") if isinstance(buckets, dict) else None
    if limits is None:
        limits = data.get("rateLimits")
    if not isinstance(limits, dict) or limits.get("limitId") not in ("codex", None):
        raise LimitError("未找到 Codex 套餐额度，停止派发。")
    if (data.get("ordinaryUsageAllowed") is not True or limits.get("rateLimitReachedType")
            or limits.get("spendControlReached") is True):
        raise LimitError("账户未确认可使用套餐内额度。请先查看 Codex 用量页。")
    credits = limits.get("credits")
    if (not isinstance(credits, dict) or credits.get("hasCredits") is not False
            or credits.get("unlimited") is not False or limits.get("individualLimit")
            or limits.get("planType") not in {"free", "go", "plus", "prolite", "pro", "promax"}):
        raise LimitError("有额外余额、按量计费或计费信息不完整，无法确认仅使用个人套餐，已暂停。")
    account = data.get("accountId")
    if not isinstance(account, str) or not account.strip():
        raise LimitError("账户无法识别，请检查 ChatGPT 登录状态。")
    windows = {}
    for name in ("primary", "secondary"):
        value = limits.get(name)
        if value is None:
            continue
        if not isinstance(value, dict):
            raise LimitError("额度窗口格式异常。")
        used, duration, reset = (value.get(k) for k in
                                 ("usedPercent", "windowDurationMins", "resetsAt"))
        if (any(type(n) is not int for n in (used, duration, reset))
                or not 0 <= used <= 100 or duration < 1 or reset <= now):
            raise LimitError("额度读数过期或不完整，请稍后查看用量。")
        windows[name] = {"used": used, "minutes": duration, "reset": reset}
    if not windows:
        raise LimitError("未读到可衡量的额度窗口，未派发任务。")
    return {"account": hashlib.sha256(account.encode()).hexdigest(), "windows": windows}


def label(minutes):
    if minutes % 1440 == 0:
        return f"{minutes // 1440} 天"
    if minutes % 60 == 0:
        return f"{minutes // 60} 小时"
    return f"{minutes} 分钟"


def ceiling(start_used, settings):
    """Whole percentage points. Never round a fractional budget upwards."""
    room = 100 - start_used
    allowance = room * settings["budget"] // 100
    return min(start_used + allowance, 100 - settings["reserve"])


def summary(start, current, settings):
    lines = []
    for name, reading in current["windows"].items():
        initial = start["windows"][name]["used"]
        used = reading["used"]
        headroom = max(0, ceiling(initial, settings) - used)
        lines.append(f'{label(reading["minutes"])}窗口剩 {100-used}% · '
                     f'本批期间账户已用 {used-initial} 点 · 还能用 {headroom} 点')
    return " / ".join(lines)


def check(start, previous, current, settings, now):
    check_identity(start, previous, current, now)
    check_budget(start, current, settings)


def check_identity(start, previous, current, now):
    for reading in (start, previous):
        if reading["account"] != current["account"]:
            raise LimitError("账户已变化，请重新开始，不跨账户续跑。")
        if reading["windows"].keys() != current["windows"].keys():
            raise LimitError("额度窗口已变化，请重新开始。")
        for key, old in reading["windows"].items():
            latest = current["windows"][key]
            if (old["minutes"] != latest["minutes"] or old["reset"] != latest["reset"]
                    or latest["reset"] <= now or latest["used"] < old["used"]):
                raise LimitError("检测到额度重置或读数变化，原批次停止，不跨周期续跑。")


def check_budget(start, current, settings):
    for key, window in current["windows"].items():
        if window["used"] >= ceiling(start["windows"][key]["used"], settings):
            raise LimitError(f'{label(window["minutes"])}窗口已到预留线或本批预算不足 1 个百分点。')
