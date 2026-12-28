"""Validated, reusable settings and a small cloud result protocol."""

import json
import math
import re
import statistics


DEFAULTS = {
    "minutes": 60, "count": 10, "parallel": 2, "budget": 100, "reserve": 10,
    "language": "", "topic": "", "repo": [], "exclude": [],
    "min_stars": 0, "max_stars": 10, "months": 6, "days": 90, "mode": "optimize",
}
REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_.-]{1,100}")
OUTCOMES = {"optimize": "项目优化", "patch": "补丁", "review": "评审", "pr": "PR"}
MARKER = "OPENRESET_RESULT "


class ControlError(Exception):
    pass


def repo_name(value):
    if (not isinstance(value, str) or not REPO.fullmatch(value)
            or value.split("/")[1] in {".", ".."}):
        raise ControlError("仓库请写作 owner/repo，例如 octocat/Hello-World。")
    return value.lower()


def settings(base, overrides):
    if not isinstance(overrides, dict) or overrides.keys() - DEFAULTS.keys():
        raise ControlError("存在未知设置，请用 --plan 核对参数。")
    result = {**DEFAULTS, **base, **overrides}
    for key in ("budget", "reserve", "minutes", "count", "parallel",
                "min_stars", "max_stars", "months", "days"):
        value = result[key]
        minimum = 0 if key in ("min_stars", "max_stars", "reserve") else 1
        maximum = {"budget": 100, "reserve": 99, "parallel": 8}.get(key, 10**9)
        if type(value) is not int or not minimum <= value <= maximum:
            raise ControlError(f"--{key.replace('_', '-')} 请填写 {minimum} 至 {maximum} 的整数。")
    if result["min_stars"] > result["max_stars"]:
        raise ControlError("最低星数不能高于最高星数。")
    if not isinstance(result["mode"], str) or result["mode"] not in OUTCOMES:
        raise ControlError("任务类型只支持 optimize、patch、review 和 pr。")
    for key, pattern in (("language", r"[\w#+. -]{0,60}"), ("topic", r"[a-z0-9-]{0,50}")):
        value = result[key]
        if not isinstance(value, str) or not re.fullmatch(pattern, value) or value != value.strip():
            raise ControlError(f"请检查 --{key}，语言如 C++，主题如 developer-tools。")
    for key in ("repo", "exclude"):
        if not isinstance(result[key], list):
            raise ControlError(f"--{key} 需要仓库列表。")
        result[key] = list(dict.fromkeys(repo_name(v) for v in result[key]))
    if set(result["repo"]) & set(result["exclude"]):
        raise ControlError("同一仓库不能同时指定和排除。")
    return result


def describe(plan):
    targets = "、".join(plan["repo"]) or "自动寻找公开开源项目"
    omit = "、".join(plan["exclude"]) or "无"
    return (
        f'OpenReset · {OUTCOMES[plan["mode"]]} · 最多 {plan["count"]} 个项目 / '
        f'{plan["minutes"]} 分钟 · 每轮最多 {width(plan)} 个\n'
        f'预算：最多用启动时剩余的 {plan["budget"]}% · 各窗口保留总量的 {plan["reserve"]}%\n'
        f'范围：{targets} · 排除：{omit}\n'
        f'筛选：{plan["language"] or "不限语言"} · {plan["topic"] or "不限主题"} · '
        f'{plan["min_stars"]}–{plan["max_stars"]} 星 · 维护 {plan["months"]} 个月 · '
        f'近 {plan["days"]} 天活跃'
    )


def width(plan):
    return min(plan["count"], len(plan["repo"]) or plan["count"],
               1 if plan["mode"] == "pr" else plan["parallel"])


def work_order(plan, visited, done, deadline):
    remaining = plan["count"] - done
    available = [repo for repo in plan["repo"] if repo not in visited]
    if remaining <= 0 or (plan["repo"] and not available):
        return None
    size = min(remaining, width(plan))
    return {
        **plan, "repo": available[:size], "limit": min(size, len(available) or size),
        "queued": max(0, len(available) - size),
        "remaining": remaining, "deadline_utc": deadline,
        # The cloud thread retains earlier records. Keep each new prompt bounded.
        "recently_seen": visited[-50:],
    }


def explicit_disclosure(model, quote):
    """Reject ambiguous snippets. The worker must still verify the original context."""
    if len(model) > 80 or len(quote) > 500 or not any(c.isalpha() for c in model):
        return False
    if re.search(r"未|不|否认|并非|没有|无关|疑似|可能|猜测|[?？]|"
                 r"\b(?:not|no|never|isn't|wasn't|didn't|maybe|possibly|probably|might|could)\b",
                 quote, re.IGNORECASE):
        return False
    label = r"(?<![A-Za-z0-9_])" + re.escape(model.strip()) + r"(?![A-Za-z0-9_])"
    return bool(re.search(
        rf"(?:generated|written|authored|rewritten)\s+by\s+{label}"
        rf"|{label}\s+(?:generated|wrote|rewrote|authored)\b"
        rf"|{label}\s*(?:自动|直接|独立)?(?:生成|编写|撰写|重写)",
        quote, re.IGNORECASE))


def comparison(item, name):
    """Check the shape and arithmetic of the cloud report, not authorship itself."""
    source = item.get("source")
    if "source" not in item:
        raise ControlError("请明确报告代码来源，无证据时填 null。")
    if source is not None:
        pattern = (r"https://github\.com/" + re.escape(name)
                   + r"/(?:pull/\d+|commit/[a-f0-9]{7,40}|blob/[a-f0-9]{7,40}/[^?#\s]+)(?:#\S+)?")
        if (not isinstance(source, dict)
                or not all(isinstance(source.get(k), str) and source[k].strip()
                           for k in ("model", "ref", "quote"))
                or not re.fullmatch(pattern, source["ref"], re.IGNORECASE)
                or not explicit_disclosure(source["model"], source["quote"])):
            raise ControlError("模型归属缺少同仓库的明确披露，不能靠风格判断。")
    gpt = item.get("gpt")
    if (not isinstance(gpt, str)
            or not re.fullmatch(r"gpt[- ]\d[\w.-]*(?: [\w.-]+)*", gpt, re.ASCII | re.I)):
        raise ControlError("未确认云端 GPT 模型，不能计作 GPT 重构。")
    if (item.get("method") not in ("refactor", "rewrite") or item.get("tests_passed") is not True
            or not all(isinstance(item.get(k), str) and item[k].strip() for k in ("module", "reproduce"))):
        raise ControlError("缺少重构范围、复测方法或通过的回归测试。")
    metric = item.get("metric")
    units = {"latency_ms": "ms", "peak_bytes": "B", "ops_per_sec": "次/秒",
             "queries": "次查询", "operations": "次操作", "failures": "项失败"}
    if not isinstance(metric, str) or metric not in units:
        raise ControlError("请提供可复核的优化指标。")
    timed = metric in ("latency_ms", "ops_per_sec", "peak_bytes")
    samples, deviations = [], []
    for key in ("before", "after"):
        values = item.get(key)
        if (not isinstance(values, list) or len(values) < (5 if timed else 1)
                or any(type(x) not in (int, float) or not 0 <= x <= 1e100
                       or not math.isfinite(x) or (timed and x == 0)
                       or (not timed and type(x) is not int) for x in values)):
            raise ControlError("优化对照数据不完整，性能指标至少需要五次同条件测量。")
        middle = statistics.median(values)
        samples.append(middle)
        if timed:
            deviations.append(statistics.median(abs(x - middle) for x in values))
    before, after = samples
    improved = after > before if metric == "ops_per_sec" else after < before
    if len(item["before"]) != len(item["after"]) or not improved:
        raise ControlError("对照样本数量不等或指标没有改善，不计为成功。")
    if timed and abs(after - before) <= sum(deviations):
        raise ControlError("中位数差异未超过两组绝对中位差之和，需复测。")
    if metric == "failures" and any(item["after"]):
        raise ControlError("回归测试仍有失败，不能计为完成。")
    return f"{before} → {after} {units[metric]}"


def receipt(answer, order, visited):
    """Validate every item before counting anything. Never execute a returned action."""
    lines = answer.strip().splitlines()
    if not lines or not lines[-1].startswith(MARKER):
        raise ControlError("缺少云端结果清单。请检查原线程，不要重复提交。")
    try:
        report = json.loads(lines[-1][len(MARKER):])
    except (ValueError, RecursionError):
        raise ControlError("云端结果清单无法解析，请检查原线程。") from None
    if not isinstance(report, dict) or type(report.get("more")) is not bool:
        raise ControlError("云端未报告是否还有候选项目。")
    items = report.get("items")
    if not isinstance(items, list) or len(items) > order["limit"]:
        raise ControlError("回执项目数异常，已停止。")
    seen = set(visited)
    done, skipped = [], []
    for item in items:
        if not isinstance(item, dict):
            raise ControlError("回执条目格式异常。")
        name = repo_name(item.get("repo"))
        if (name in seen or name in order["exclude"]
                or (order["repo"] and name not in order["repo"])):
            raise ControlError("回执包含重复或范围外项目，请核对原线程。")
        seen.add(name)
        result, evidence = item.get("result"), item.get("evidence")
        if not isinstance(evidence, str) or not evidence.strip():
            raise ControlError("缺少交付证据或跳过原因。")
        if result == "skip":
            skipped.append(name)
            continue
        expected = "ready" if order["mode"] == "pr" else order["mode"]
        if result != expected:
            raise ControlError("交付类型与授权不一致，请人工核对。")
        entry = {"repo": name}
        if result == "optimize" or (result == "ready" and order.get("prior_mode") != "patch"):
            entry["comparison"] = comparison(item, name)
        if result == "ready":
            if (order["limit"] != 1 or item.get("tests_passed") is not True
                    or item.get("review_passed") is not True or not isinstance(item.get("delivery"), dict)):
                raise ControlError("投稿需要单项目、已回测且独立复核通过的改动包。")
            # Only in memory. The coordinator removes it before writing any checkpoint.
            entry["delivery"] = item["delivery"]
        done.append(entry)
    return done, skipped, report["more"]
