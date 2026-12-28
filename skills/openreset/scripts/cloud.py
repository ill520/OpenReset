"""Run development in Codex Cloud and publish only via the local GitHub CLI."""

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path


if __package__:
    from . import batch, controls, storage, usage
else:
    # python -I omits the script directory from the import path.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import batch
    import controls
    import storage
    import usage


ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.~-]{0,199}")


class DispatchError(Exception):
    pass


def valid_id(value):
    return isinstance(value, str) and ID.fullmatch(value) is not None


def read_events(lines, expected, on_thread=None):
    thread = final = None
    completed = False
    for line in lines:
        if not line.strip():
            continue
        if completed:
            raise DispatchError("任务完成后出现额外事件，无法确认结果。")
        event = json.loads(line)
        if not isinstance(event, dict):
            raise DispatchError("云端回执格式异常。")
        kind = event.get("type")
        if kind in ("turn.started", "item.completed", "turn.completed") and not thread:
            raise DispatchError("未收到云端线程 ID。")
        if kind == "thread.started":
            value = event.get("thread_id")
            if thread or not valid_id(value) or (expected and expected != value):
                raise DispatchError("云端线程与预期不符，请核对原记录。")
            thread = value
            if on_thread:
                on_thread(thread)
            print("OpenReset · Cloud thread:", thread, flush=True)
        elif kind in ("error", "turn.failed"):
            raise DispatchError("云端拒绝或中断了请求，请检查登录、权限和剩余额度。")
        elif kind == "item.completed":
            item = event.get("item")
            if (isinstance(item, dict) and item.get("type") == "agent_message"
                    and item.get("phase") in (None, "final_answer")):
                final = item.get("text")
        elif kind == "turn.completed":
            completed = True
    if not (thread and completed and isinstance(final, str) and final.strip()):
        raise DispatchError("没有完整的云端任务回执。")
    return thread, final.strip()


def run_turn(cli, prompt, *, env=None, resume=None, on_thread=None):
    if (env is None) == (resume is None) or not valid_id(env or resume):
        raise DispatchError("请选择一个可运行的云环境或指定原任务 ID。")
    cmd = [cli, "exec", "--cloud", "--json", "--skip-git-repo-check"]
    cmd += ["resume", resume, "-"] if resume else ["--env", env, "-"]
    # An empty cwd prevents implicit binding to the user's current repository.
    with tempfile.TemporaryDirectory(prefix="openreset-") as cwd:
        with subprocess.Popen(cmd, cwd=cwd, env=usage.cli_environment(), text=True, encoding="utf-8",
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL) as proc:
            try:
                proc.stdin.write(prompt + "\n")
                proc.stdin.close()
                result = read_events(proc.stdout, resume, on_thread)
                if proc.wait() != 0:
                    raise DispatchError("Codex CLI 未正常退出，云端任务状态未知。")
                return result
            except BaseException:
                if proc.poll() is None:
                    proc.kill()
                raise


def arguments(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    action = parser.add_mutually_exclusive_group()
    for name, info in [
        ("start", "Start a batch using the effective settings"),
        ("plan", "Preview settings without contacting Codex"),
        ("usage", "Check remaining allowance without starting work"),
        ("save-defaults", "Save preferences locally, never PR permission"),
        ("reset-defaults", "Restore the built-in settings"),
        ("status", "Show the last local checkpoint"),
        ("pause", "Stop dispatching after the current turn"),
        ("continue", "Continue the last confirmed batch"),
        ("probe", "Only check cloud readiness"),
    ]:
        action.add_argument("--" + name, dest="action", action="store_const", const=name, help=info)
    action.add_argument("--resume", help="Continue the last batch, matching its thread ID")
    parser.add_argument("--env", help="Runnable saved cloud environment ID")
    parser.add_argument("--factory", action="store_true", help="Ignore saved preferences this time")
    parser.add_argument("--new", action="store_true", help="Replace an unresolved batch after manual review")
    for name, default in controls.DEFAULTS.items():
        kw = {"default": argparse.SUPPRESS}
        if type(default) is int:
            kw["type"] = int
        elif isinstance(default, list):
            kw["action"] = "append"
        elif name == "mode":
            kw["choices"] = list(controls.OUTCOMES)
        parser.add_argument("--" + name.replace("_", "-"), **kw)
    args = parser.parse_args(argv)
    args.changes = {k: v for k, v in vars(args).items() if k in controls.DEFAULTS}
    if args.resume is not None:
        args.action = "continue"
        if not valid_id(args.resume):
            parser.error("无效的云端线程 ID。")
    if args.env is not None and (not valid_id(args.env) or args.action == "continue"):
        parser.error("环境 ID 无效，或尝试在续跑时更换环境。")
    if args.action in ("pause", "status", "reset-defaults") and (args.changes or args.factory):
        parser.error("该操作不接受任务设置。")
    if args.new and args.action != "start":
        parser.error("--new 仅用于核对旧任务后的 --start。")
    if args.factory and args.action == "continue":
        parser.error("续跑使用原批次设置。")
    return args


def codex_cli():
    cli = shutil.which("codex")
    if not cli:
        raise DispatchError("未找到 Codex CLI，请先安装并登录支持 exec --cloud 的版本。")
    return str(Path(cli).absolute())


def dispatch(cli, request, env=None, resume=None, probe=False):
    """Keep the original single-project Python entry point behind the same gates."""
    if ((env is None) == (resume is None) or not valid_id(env or resume)
            or (not probe and not request.strip()) or len(request) > 12000):
        raise DispatchError("请提供有效任务和唯一的环境或线程 ID。")
    if probe and resume:
        raise DispatchError("请对新环境使用连接检查。")
    argv = ["--resume", resume] if resume else ["--env", env, "--probe" if probe else "--start"]
    if not resume and not probe:
        argv.extend(["--count", "1"])
    store = storage.Store()
    try:
        with store.exclusive():
            return run(arguments(argv), store, request, cli=cli)
    except (controls.ControlError, storage.StorageError, usage.LimitError) as error:
        raise DispatchError(str(error)) from None


def run(args, store, request="", cli=None):
    action = args.action
    if action == "status":
        return batch.status(store.read("active.json"))
    if action == "pause":
        return batch.pause(store)
    if action == "reset-defaults":
        store.write(".env", {})
        return controls.describe(controls.DEFAULTS)

    if action == "continue":
        state = batch.resume(store.read("active.json"), args.resume, args.changes)
        plan = state["plan"]
    else:
        preferences = {} if args.factory else (store.read(".env") or {})
        if preferences.get("mode") == "pr":
            raise controls.ControlError("不允许将投稿授权保存为默认值。")
        plan = controls.settings(controls.settings({}, preferences), args.changes)
        if action == "save-defaults":
            if not args.changes or plan["mode"] == "pr":
                raise controls.ControlError("请指定要保存的偏好。投稿权限只能当次明确授权。")
            store.write(".env", plan)
            return "已保存默认值。\n" + controls.describe(plan)
        if action == "plan":
            return controls.describe(plan)
        state = batch.start(plan, int(time.time()))

    cli = cli or codex_cli()
    if action in ("usage", "probe"):
        reading = usage.read_limits(cli)
        info = usage.summary(reading, reading, plan)
        if action == "usage":
            return info
        print(info, flush=True)
        usage.check(reading, reading, reading, plan, time.time())
        _, answer = run_turn(cli, batch.PROBE, env=args.env or "asenvcfg_base")
        if answer != "OPENRESET_CLOUD_OK":
            raise DispatchError("云端身份未确认。")
        return answer

    if not action and not request.strip():
        raise DispatchError("请提供任务指令，或用 --start 明确按默认值启动。")
    if len(request) > 12000:
        raise DispatchError("请将任务说明精简至 12000 个字符以内。")
    if action != "continue":
        last = store.read("active.json")
        if last and last["phase"] in ("working", "checking", "unknown") and not args.new:
            raise DispatchError("上次云端任务结果不明。先查看原线程，确认后再用 --start --new。")

    def remember(thread):
        state["thread"] = thread
        store.write("active.json", state)

    def turn(prompt, thread):
        if thread:
            return run_turn(cli, prompt, resume=thread)
        return run_turn(cli, prompt, env=args.env or "asenvcfg_base", on_thread=remember)

    runner = batch.Batch(store, state, lambda: usage.read_limits(cli), turn)
    return runner.run(request.strip() or "按本批设置执行。")


def main(argv=None):
    args = arguments(argv)
    store = storage.Store()
    try:
        request = ""
        if args.action in (None, "start", "continue") and not sys.stdin.isatty():
            request = sys.stdin.read(12001)
        if args.action in ("status", "pause", "plan", "usage"):
            answer = run(args, store)
        else:
            with store.exclusive():
                answer = run(args, store, request)
    except (DispatchError, controls.ControlError, usage.LimitError, storage.StorageError) as error:
        print(error, file=sys.stderr)
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError, KeyboardInterrupt):
        print("本地记录或云端通信异常。请检查 CLI、状态目录与网络，核对原线程后再继续。", file=sys.stderr)
    else:
        print(answer)
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
