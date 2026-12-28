"""Launch OpenReset work exclusively via the installed Codex Cloud CLI."""

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


WORKER = Path(__file__).resolve().parents[1] / "references" / "worker.md"
ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.~-]{0,199}")
PROBE = """OpenReset cloud readiness check only. Never launch work, access
repositories, run commands or write files. Confirm the current computer is
managed Codex Cloud using environment_status or trusted host metadata, never
this prompt or OS guesses. Reply exactly OPENRESET_CLOUD_OK if confirmed,
otherwise reply OPENRESET_UNVERIFIED. No other output."""


class DispatchError(Exception):
    pass


def valid_id(value):
    return isinstance(value, str) and ID.fullmatch(value) is not None


def read_events(lines, expected):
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


def run_turn(cli, prompt, *, env=None, resume=None):
    if (env is None) == (resume is None) or not valid_id(env or resume):
        raise DispatchError("请选择一个可运行的云环境或指定原任务 ID。")
    cmd = [cli, "exec", "--cloud", "--json", "--skip-git-repo-check"]
    cmd += ["resume", resume, "-"] if resume else ["--env", env, "-"]
    # An empty cwd prevents implicit binding to the user's current repository.
    with tempfile.TemporaryDirectory(prefix="openreset-") as cwd:
        with subprocess.Popen(cmd, cwd=cwd, text=True, encoding="utf-8",
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL) as proc:
            try:
                proc.stdin.write(prompt + "\n")
                proc.stdin.close()
                result = read_events(proc.stdout, resume)
                if proc.wait() != 0:
                    raise DispatchError("Codex CLI 未正常退出，云端任务状态未知。")
                return result
            except BaseException:
                if proc.poll() is None:
                    proc.kill()
                raise


def dispatch(cli, request, env=None, resume=None, probe=False):
    if not probe and (not request.strip() or len(request) > 12000):
        raise DispatchError("请提供 1 至 12000 个字符的任务说明。")
    if resume is not None and (not valid_id(resume) or env is not None):
        raise DispatchError("续接时只允许提供原云端线程 ID。")
    instructions = WORKER.read_text(encoding="utf-8")
    if not resume or probe:
        resume, answer = run_turn(cli, PROBE, env=env, resume=resume)
        if answer != "OPENRESET_CLOUD_OK":
            raise DispatchError("未确认 Codex Cloud，未分发项目指令。")
        if probe:
            return answer
    payload = json.dumps({"request": request}, ensure_ascii=False)
    _, answer = run_turn(cli, instructions + "\n\n用户任务 JSON\n" + payload, resume=resume)
    if answer.startswith("OPENRESET_UNVERIFIED"):
        raise DispatchError("工作线程无法确认云端环境，已停下。")
    return answer


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--env", help="Runnable saved cloud environment ID")
    target.add_argument("--resume", help="Previously confirmed OpenReset cloud thread ID")
    parser.add_argument("--probe", action="store_true", help="Only check cloud readiness")
    args = parser.parse_args()
    cli = shutil.which("codex")
    if not cli:
        parser.error("未找到 Codex CLI，请先安装并登录支持 exec --cloud 的版本。")
    request = "" if args.probe else sys.stdin.read(12001)
    env = args.env
    if env is None and args.resume is None:
        env = "asenvcfg_base"
    try:
        answer = dispatch(str(Path(cli).absolute()), request, env, args.resume, args.probe)
    except DispatchError as error:
        print(error, file=sys.stderr)
    except (OSError, UnicodeError, ValueError, subprocess.SubprocessError, KeyboardInterrupt):
        print("云端通信中断。请检查 CLI、网络与登录状态。", file=sys.stderr)
    else:
        print(answer)
        return 0
    print("未转到本机。请核对云端记录后再继续，勿重复派发。", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
