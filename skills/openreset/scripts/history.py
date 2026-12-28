"""Read public PR history with the cloud coordinator's GitHub CLI."""

import argparse
import json
import re
import subprocess
import sys


REPOSITORY = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_.-]{1,100}")
MARKER = re.compile(
    r"<!--\s*(?:(?:OpenReset|OpenToken|TokensForEveryone):v1\s*"
    r"|TokensForEveryone[ \t]*\r?\n(?:(?!-->)[\s\S])*?)-->",
    re.IGNORECASE,
)


def page_from_github(repo, page):
    path = (f"repos/{repo}/pulls?state=all&per_page=100&page={page}"
            "&sort=created&direction=asc")
    response = subprocess.run(
        ["gh", "api", "--hostname", "github.com", "--method", "GET", path,
         "--jq", 'map(if has("body") then {number, body} else {number} end)'],
        capture_output=True, check=True, timeout=45,
    )
    return json.loads(response.stdout)


def find_marker(repo, fetch=page_from_github):
    if not REPOSITORY.fullmatch(repo) or repo.split("/")[1] in {".", ".."}:
        raise ValueError("请使用 owner/repo 格式的 GitHub 仓库名")
    seen = set()
    page = 1
    while True:
        rows = fetch(repo, page)
        if not isinstance(rows, list) or len(rows) > 100:
            raise ValueError("PR 分页格式异常")
        for row in rows:
            if not isinstance(row, dict) or "body" not in row:
                raise ValueError("PR 缺少正文信息")
            number, body = row.get("number"), row["body"]
            if type(number) is not int or number <= 0 or number in seen:
                raise ValueError("PR 编号缺失或分页重复")
            seen.add(number)
            if body is not None and not isinstance(body, str):
                raise ValueError("PR 正文格式异常")
            if MARKER.search(body or ""):
                return number
        if len(rows) < 100:
            return None
        page += 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repository", help="owner/repo")
    repo = parser.parse_args().repository
    try:
        number = find_marker(repo)
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError, UnicodeError):
        print("暂缓。请核对云端 gh、只读权限、网络和 GitHub 限流后重查。", file=sys.stderr)
        return 2
    except ValueError as error:
        print(f"暂缓。{error}", file=sys.stderr)
        return 2
    if number:
        print(f"跳过，已有贡献 https://github.com/{repo}/pull/{number}")
        return 1
    print("没有发现历史水印，仍需核对相似 PR 和贡献政策。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
