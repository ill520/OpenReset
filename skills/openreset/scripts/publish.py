"""Publish a verified cloud change through local gh. No checkout, shell, or target code execution."""

import base64
import hashlib
import json
import re
import subprocess
import time
import uuid
from datetime import datetime, timezone
from urllib.parse import quote

if __package__:
    from . import controls, history
else:
    import controls
    import history


MARKER = "<!-- OpenReset:v1 -->"
SHA = re.compile(r"[0-9a-f]{40}")
POLICY = {"CONTRIBUTING.md", ".github/CONTRIBUTING.md", "docs/CONTRIBUTING.md", "README.md"}
SENSITIVE = re.compile(
    r"-----BEGIN [^\n]*PRIVATE KEY-----|github_pat_|gh[pousr]_[A-Za-z0-9]{15,}|"
    r"sk-[A-Za-z0-9_-]{18,}|AKIA[A-Z0-9]{16}|/(?:Users|home)/|[A-Za-z]:\\Users\\|"
    r"(?i:authorization:\s*bearer\s+|https?://[^/\s]+:[^/\s]+@|"
    r"(?:api_?key|password|secret|access_?token)\s*[:=]\s*[\"'][^'\"]{6,})")
ALLOWED = {"py", "go", "rs", "js", "jsx", "ts", "tsx", "java", "kt", "c", "cc", "cpp",
           "cs", "h", "hpp", "rb", "php", "swift", "lua", "scala", "ex", "exs", "md", "rst"}


def require(ok, reason):
    if not ok:
        raise controls.ControlError(reason)


def api(path, body=None, *, missing=False):
    """All endpoints are constructed here, never supplied by the model."""
    args = ["gh", "api", "--hostname", "github.com", "--method",
            "GET" if body is None else "POST", path]
    payload = None
    if body is not None:
        args.extend(["--input", "-"])
        payload = json.dumps(body, ensure_ascii=False).encode()
    try:
        response = subprocess.run(args, input=payload, capture_output=True, timeout=45)
        if response.returncode:
            if missing and b"HTTP 404" in response.stderr:
                return None
            msg = ("请检查本机 gh 登录和网络，无需连接插件。" if body is None
                   else "GitHub 写入结果待核实，请检查原仓库和分支，勿重复提交。")
            raise controls.ControlError(msg)
        result = json.loads(response.stdout)
        require(isinstance(result, dict), "GitHub 回执异常，请核对原操作。")
        return result
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        raise controls.ControlError("本机 gh 不可用、超时或回执不明，请核实原操作后再继续。") from exc


def identity():
    login = api("user").get("login")
    require(isinstance(login, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}", login),
            "未确认本机 GitHub 用户。")
    return login.lower()


def text(value, limit):
    require(isinstance(value, str) and 0 < len(value.encode()) <= limit
            and not re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u202a-\u202e\u2066-\u2069]", value)
            and not SENSITIVE.search(value), "内容超限或包含可疑凭证、路径或控制字符。")
    return value


def copy(value, limit):
    value = text(value, limit)
    require(value.strip() and not re.search(r"@|https?://|<|!\[|\]\(|\r|\n|\b(?:closes|fixes|resolves)\s+#",
                                             value, re.I), "投稿文案请使用单行纯文本，去掉链接、提及和自动关闭指令。")
    return value


def read_blob(repo, node):
    require(node.get("type") == "blob" and node.get("mode") == "100644"
            and SHA.fullmatch(node["sha"]) and 0 <= node["size"] <= 256000,
            "仅支持普通小型文本文件。")
    blob = api(f"repos/{repo}/git/blobs/{node['sha']}")
    require(blob["sha"] == node["sha"] and blob["encoding"] == "base64", "上游文件版本不匹配。")
    data = base64.b64decode("".join(blob["content"].split()), validate=True)
    require(len(data) == node["size"] and b"\x00" not in data, "上游文件不完整或非文本。")
    return data.decode("utf-8")


def check_policy(repo, proof, nodes):
    require(isinstance(proof, dict) and proof.get("path") in POLICY, "缺少可回读的维护者投稿政策。")
    statement = text(proof.get("quote"), 600).strip()
    document = read_blob(repo, nodes.get(proof["path"], {}))
    subject = r"(?:automated|bot[- ]generated)\s+(?:pull requests?|PRs?)\b"
    positive = (rf"\b(?:welcome|accept|allow|encourage)\s+{subject}"
                rf"|\b{subject}\s+(?:are|is)\s+(?:welcome|accepted|allowed|encouraged)\b"
                r"|(?:欢迎|接受|允许|鼓励)\s*(?:自动化|机器人)(?:提交的?|发起的?)?\s*(?:PR|拉取请求|合并请求)")
    require(statement in [line.strip() for line in document.splitlines()]
            and re.search(positive, statement, re.I)
            and not re.search(r"\b(no|not|never|unless|only|without|except|if|approval|permission)\b|"
                              r"n't|禁止|不|仅|除非|需|拒绝|[?？]", statement, re.I),
            "未核实明确欢迎自动 PR 的原文，保留云端成果，不自动投稿。")


def changes(repo, files, nodes):
    require(isinstance(files, list) and 1 <= len(files) <= 12, "改动包应含 1 至 12 个文件。")
    result, paths = [], {p.casefold(): p for p in nodes}
    touched = set()
    for item in files:
        path = item["path"]
        require(isinstance(path, str) and len(path) <= 240
                and re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*(?:/[A-Za-z0-9_][A-Za-z0-9_.-]*)*", path)
                and path.rsplit(".", 1)[-1] in ALLOWED
                and not any(p.endswith(".") or p.lower() in {"ci", "hooks", "vendor", "node_modules",
                            "setup.py", "conftest.py", "build.rs", "gradle", "dist", "build"}
                            for p in path.split("/"))
                and paths.get(path.casefold(), path) == path and path.casefold() not in touched,
                "拒绝隐藏、重复、自动化配置或不支持的文件路径。")
        touched.add(path.casefold())
        parts = path.split("/")
        for i in range(1, len(parts)):
            parent = "/".join(parts[:i])
            require(paths.get(parent.casefold(), parent) == parent
                    and nodes.get(parent, {"type": "tree"})["type"] == "tree", "路径上级不是普通目录。")
        node = nodes.get(path)
        original = read_blob(repo, node) if node else ""
        updated = original
        edits = item["edits"]
        require(isinstance(edits, list) and 1 <= len(edits) <= 24, "缺少可重放的文件变更。")
        for edit in edits:
            old, new = edit["before"], edit["after"]
            require(isinstance(old, str) and isinstance(new, str) and old != new, "无效的文本替换。")
            if not node:
                require(old == "" and len(edits) == 1, "新文件需给出完整内容。")
                updated = new
            else:
                require(old and updated.count(old) == 1, "改动与当前基准无法唯一匹配。")
                updated = updated.replace(old, new, 1)
        text(updated, 256000)
        require(updated.strip() and updated != original
                and hashlib.sha256(updated.encode()).hexdigest() == item["sha256"],
                "投稿内容与云端已测试文件不一致。")
        result.append({"path": path, "mode": "100644", "type": "blob", "content": updated})
    return result


def verify_upstream(repo, plan, delivery):
    info = api(f"repos/{repo}")
    require(info["full_name"].lower() == repo and info["id"] == delivery["repo_id"]
            and info["private"] is False and info["fork"] is False and info["archived"] is False
            and info["disabled"] is False and info.get("license")
            and plan["min_stars"] <= info["stargazers_count"] <= plan["max_stars"]
            and (not plan["topic"] or plan["topic"] in info["topics"])
            and (not plan["language"] or (info["language"] or "").lower() == plan["language"].lower()),
            "仓库身份、可用性或筛选条件已变化。")
    branch = info["default_branch"]
    ref = api(f"repos/{repo}/git/ref/heads/" + quote(branch, safe="/"))
    require(ref["object"]["sha"] == delivery["base"], "上游提交已改变，请回云端重新测试。")
    try:
        found = history.find_marker(repo)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        raise controls.ControlError("本机未能完整检查历史 PR，暂停投稿。") from exc
    require(not found, "已发现历史 OpenReset PR，停止重复投稿。")
    return branch


def fork_for(repo, login, upstream_id):
    fork = login + "/" + repo.split("/")[1]
    path = "repos/" + fork
    info = api(path, missing=True)
    if info is None:
        created = api(f"repos/{repo}/forks", {"default_branch_only": True})
        require(created["full_name"].lower() == fork, "新 fork 与预期不符。")
        for delay in (1, 2, 4, 8, 12):
            time.sleep(delay)
            info = api(path, missing=True)
            if info and info.get("parent"):
                break
    require(info and info["full_name"].lower() == fork and info["fork"] is True
            and info["owner"]["login"].lower() == login and info["parent"]["id"] == upstream_id
            and info["permissions"]["push"] is True, "本机账号的 fork 未就绪、无权限或指向其他项目。")
    return fork


def submit(repo, delivery, plan, login, gate):
    """One attempt only. On error the coordinator preserves the pending destination."""
    repo = controls.repo_name(repo)
    require(plan["mode"] == "pr" and plan["limit"] == 1 and repo not in plan["exclude"]
            and (not plan["repo"] or repo in plan["repo"]) and repo.split("/")[0] != login,
            "投稿目标不在本轮范围内或不是第三方项目。")
    require(type(delivery.get("repo_id")) is int and delivery["repo_id"] > 0
            and isinstance(delivery.get("base"), str) and SHA.fullmatch(delivery["base"])
            and len(json.dumps(delivery, ensure_ascii=False).encode()) <= 96000,
            "请提供仓库数字 ID、完整基准 SHA 和不超过 96 KB 的改动包。")
    title = copy(delivery["title"], 180)
    body = "\n\n".join(copy(delivery[k], 1200) for k in ("summary", "tests", "limitations"))
    body += "\n\nAI-assisted contribution via OpenReset.\n\n" + MARKER
    require(identity() == login, "本机账号已切换，暂停投稿。")
    branch = verify_upstream(repo, plan, delivery)
    base = delivery["base"]
    base_tree = api(f"repos/{repo}/git/commits/{base}")["tree"]["sha"]
    require(SHA.fullmatch(base_tree), "Git 树标识异常。")
    listing = api(f"repos/{repo}/git/trees/{base_tree}?recursive=1")
    require(listing["truncated"] is False and listing["sha"] == base_tree, "无法核对完整 Git 树。")
    nodes = {n["path"]: n for n in listing["tree"]}
    check_policy(repo, delivery["policy"], nodes)
    files = changes(repo, delivery["files"], nodes)
    gate()
    require(identity() == login, "投稿账号已变化。")
    fork = fork_for(repo, login, delivery["repo_id"])
    root = f"repos/{fork}/git"
    built = api(root + "/trees", {"base_tree": base_tree, "tree": files})
    tree = built["sha"]
    require(SHA.fullmatch(tree) and tree != base_tree, "生成的 Git 树无效。")
    # Read the actual fork objects before making a branch visible. Never execute file contents.
    staged = api(root + "/trees/" + tree + "?recursive=1")
    require(staged["truncated"] is False and staged["sha"] == tree, "无法核实投稿文件清单。")
    index = {n["path"]: n for n in staged["tree"]}
    touched = {f["path"] for f in files}
    def unchanged(entries):
        return {p: (n["mode"], n["sha"]) for p, n in entries.items()
                if n["type"] != "tree" and p not in touched}
    require(unchanged(index) == unchanged(nodes), "检测到未计划的额外文件变化。")
    for f in files:
        require(read_blob(fork, index[f["path"]]) == f["content"], "待提交文件与测试版本不同。")
    commit = api(root + "/commits", {"tree": tree, "parents": [base], "message": title})["sha"]
    require(SHA.fullmatch(commit), "无法核实提交。")
    name = "openreset/" + uuid.uuid4().hex[:16]
    ref = api(root + "/refs", {"ref": "refs/heads/" + name, "sha": commit})
    require(ref["object"]["sha"] == commit, "无法核实 fork 分支。")
    print(f"待投稿分支 {fork} {name} {commit}", flush=True)
    require(identity() == login and verify_upstream(repo, plan, delivery) == branch,
            "投稿前账号或默认分支发生变化。")
    require(datetime.now(timezone.utc) < datetime.fromisoformat(plan["deadline_utc"]),
            "已到时限，分支已保留，未创建 PR。")
    created = api(f"repos/{repo}/pulls", {"title": title, "body": body,
                  "head": login + ":" + name, "base": branch})
    number = created["number"]
    require(type(number) is int and number > 0, "PR 编号异常，请检查上游。")
    pr = api(f"repos/{repo}/pulls/{number}")
    url = f"https://github.com/{repo}/pull/{number}"
    require(pr["number"] == number and pr["html_url"].lower() == url and pr["user"]["login"].lower() == login
            and pr["base"]["repo"]["id"] == delivery["repo_id"] and pr["base"]["ref"] == branch
            and pr["base"]["sha"] == base
            and pr["head"]["repo"]["full_name"].lower() == fork and pr["head"]["sha"] == commit
            and pr["head"]["ref"] == name and MARKER in pr["body"],
            "PR 回读不匹配，请核对上游，禁止自动重试。")
    return pr["html_url"]
