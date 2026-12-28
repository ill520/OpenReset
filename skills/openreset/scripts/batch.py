"""Synchronous, bounded Codex Cloud batches. Each turn needs a fresh allowance."""

import json
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

if __package__:
    from . import controls, publish, usage
else:
    import controls
    import publish
    import usage


WORKER = Path(__file__).resolve().parents[1] / "references" / "worker.md"
PROBE = """OpenReset cloud readiness check only. Never launch work, access
repositories, run commands or write files. Confirm the current computer is
managed Codex Cloud using environment_status or trusted host metadata, never
this prompt or OS guesses. Reply exactly OPENRESET_CLOUD_OK if confirmed,
otherwise reply OPENRESET_UNVERIFIED. No other output."""


def start(plan, now):
    return {"batch": uuid.uuid4().hex, "plan": plan, "started": now, "thread": None,
            "phase": "ready", "done": [], "skipped": [], "round": 0,
            "baseline": None, "latest": None}


def deadline(state):
    end = state["started"] + state["plan"]["minutes"] * 60
    if state["baseline"]:
        for window in state["baseline"]["windows"].values():
            end = min(end, window["reset"])
    return end


def status(state):
    if not state:
        return "还没有 OpenReset 批次。"
    plan = state["plan"]
    elapsed = max(0, state.get("finished", int(time.time())) - state["started"])
    lines = [controls.describe(plan),
             f'进度：{len(state["done"])}/{plan["count"]} · 跳过 {len(state["skipped"])} · '
             f'已用 {elapsed // 60} 分钟',
             f'状态：{state.get("reason", state["phase"])}']
    if state["thread"]:
        lines.append("Cloud thread: " + state["thread"])
    if state.get("pending"):
        lines.append("待核对投稿：" + state["pending"])
    if state["latest"]:
        lines.append("上次读数：" + usage.summary(state["baseline"], state["latest"], plan))
    for item in state["done"][-10:]:
        lines.append(item.get("url", item["repo"]) + (" · " + item["comparison"] if "comparison" in item else ""))
    return "\n".join(lines)


def pause(store):
    state = store.read("active.json")
    if not state or state["phase"] not in ("ready", "checking", "working"):
        raise controls.ControlError("没有正在派发的批次。")
    store.write("pause.json", {"batch": state["batch"]})
    return "已请求暂停。当前云端轮次可能仍在运行，下一轮不会派发。"


def resume(state, thread, changes):
    if not state or not state.get("thread") or (thread and thread != state["thread"]):
        raise controls.ControlError("未找到对应的本机批次，请先查看进度并核对原云端线程。")
    if state["phase"] in ("working", "checking", "unknown"):
        raise controls.ControlError("上一轮结果不明。请先查看原云端线程，不自动重试。")
    plan = state["plan"]
    if changes.keys() - {"mode", "count", "budget", "reserve", "minutes", "parallel"}:
        raise controls.ControlError("续跑不能更换项目范围。如需改范围，请发起新任务。")
    if plan["mode"] == "pr" and changes.get("mode") != "pr":
        raise controls.ControlError("续跑投稿需要再次明确授权提交 PR。")
    if changes.get("mode", plan["mode"]) != plan["mode"]:
        if plan["mode"] not in ("optimize", "patch") or changes["mode"] != "pr" or not state["done"]:
            raise controls.ControlError("只能将已交付的优化或补丁转成投稿任务。")
        names = [item["repo"] for item in state["done"]]
        if len(names) != 1:
            raise controls.ControlError("有多份改动，请先在原云端线程选定要提交的改动。")
        plan = {**plan, "repo": names, "count": 1}
        state = {**state, "done": [], "skipped": [], "prior_mode": state["plan"]["mode"]}
    # A pause belongs to one dispatch attempt. Preserve its original clock and budget.
    resumed = {**state, "plan": controls.settings(plan, changes),
               "batch": uuid.uuid4().hex, "phase": "ready"}
    resumed.pop("finished", None)
    return resumed


class Batch:
    def __init__(self, store, state, meter, turn):
        self.store = store
        self.state = state
        self.meter = meter
        self.turn = turn

    def save(self, phase, reason):
        self.state.update(phase=phase, reason=reason)
        if phase in ("complete", "stopped", "unknown"):
            self.state["finished"] = int(time.time())
        self.store.write("active.json", self.state)

    def gate(self):
        state = self.state
        plan = state["plan"]
        now = int(time.time())
        if now < state["started"] or now >= deadline(state):
            raise usage.LimitError("已到运行期限或额度重置时间。")
        if (self.store.read("pause.json") or {}).get("batch") == state["batch"]:
            raise usage.LimitError("已按要求暂停。")
        current = self.meter()
        if state["baseline"] is None:
            state["baseline"] = state["latest"] = current
        previous = state["latest"]
        usage.check_identity(state["baseline"], previous, current, int(time.time()))
        state["latest"] = current
        print(usage.summary(state["baseline"], current, plan), flush=True)
        usage.check_budget(state["baseline"], current, plan)
        if time.time() >= deadline(state):
            raise usage.LimitError("已到运行期限或额度重置时间。")
        if (self.store.read("pause.json") or {}).get("batch") == state["batch"]:
            raise usage.LimitError("已按要求暂停。")

    def run(self, request):
        try:
            return self._run(request)
        except usage.LimitError as error:
            if self.state["thread"]:
                self.save("paused", str(error))
            raise
        except BaseException:
            if self.state["phase"] in ("checking", "working"):
                self.save("unknown", "回执不明，请核对原云端线程，禁止盲目重发。")
            raise

    def _run(self, request):
        state = self.state
        plan = state["plan"]
        instructions = WORKER.read_text(encoding="utf-8")
        print(controls.describe(plan), flush=True)
        if plan["mode"] == "pr":
            login = publish.identity()
            if login != state.setdefault("publisher", login):
                raise controls.ControlError("本机 GitHub 账号发生变化，不能继续原投稿批次。")
            print("本机 GitHub 投稿账号：" + login, flush=True)
        if not state["thread"]:
            self.gate()
            self.save("checking", "正在确认云端环境")
            thread, answer = self.turn(PROBE, None)
            state["thread"] = thread
            if answer != "OPENRESET_CLOUD_OK":
                raise controls.ControlError("未确认 Codex Cloud，未分发项目指令。")
            self.save("ready", "云端已确认")

        visited = [item["repo"] for item in state["done"]] + state["skipped"]
        empty_rounds = 0
        while True:
            order = controls.work_order(plan, visited, len(state["done"]),
                                        datetime.fromtimestamp(deadline(state), timezone.utc).isoformat())
            if order is None:
                self.save("complete", "已达目标或指定项目已全部处理。")
                break
            self.gate()
            state["round"] += 1
            if plan["mode"] == "pr":
                order["prior_mode"] = state.get("prior_mode", "optimize")
            payload = {"request": request, "order": order, "round": state["round"]}
            prompt = instructions + "\n\n用户任务 JSON\n" + json.dumps(payload, ensure_ascii=False)
            self.save("working", f'第 {state["round"]} 轮正在云端处理')
            thread, answer = self.turn(prompt, state["thread"])
            if thread != state["thread"]:
                raise controls.ControlError("云端线程发生变化，请核对原任务。")
            if answer.startswith("OPENRESET_UNVERIFIED"):
                raise controls.ControlError("工作线程无法确认云端环境，已停下。")
            # The last line can contain source code. Never echo a publication payload.
            print(answer.rpartition("\n")[0] if plan["mode"] == "pr" else answer, flush=True)
            done, skipped, more = controls.receipt(answer, order, visited)
            if plan["mode"] == "pr" and done:
                entry = done[0]
                delivery = entry.pop("delivery")
                state["pending"] = entry["repo"]
                self.save("working", "正在本机核对并投稿，请勿重复启动")
                entry["url"] = publish.submit(entry["repo"], delivery, order, state["publisher"], self.gate)
                del state["pending"]
                print("已回读确认 " + entry["url"], flush=True)
            state["done"].extend(done)
            state["skipped"].extend(skipped)
            visited.extend([item["repo"] for item in done] + skipped)
            self.save("ready", "已保存回执")
            empty_rounds = 0 if done else empty_rounds + 1
            if len(state["done"]) >= plan["count"] or (plan["repo"] and len(visited) == len(plan["repo"])):
                self.save("complete", "已达目标或指定项目已全部处理。")
                break
            if not more or not (done or skipped) or empty_rounds >= 2:
                self.save("stopped", "云端已收尾、缺少候选或连续两轮没有交付。")
                break
            request = "继续原任务。遵守原用户范围与限制，排除已处理项目。"
        return status(state)
