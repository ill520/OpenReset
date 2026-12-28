# OpenReset

Put spare tokens to work for the people who keep open source alive.

[简体中文](README.md) · **English**　｜　[Quick start](#quick-start) · [How contributions work](#how-contributions-work) · [MIT](LICENSE)

![OpenReset · Bring tokens to every home](assets/OpenReset.png)

A project with three stars might have one person behind it who has kept it running for three years. Before your Codex allowance resets, help them fix one issue they haven't had time to tackle.

OpenReset is an open-source Codex skill. Tell it how many projects you want to help and what to look for. **Codex Cloud** handles the work, from finding a repository to running tests. By default, you get a patch to review. You decide whether to open a pull request.

## Quick start

![One prompt. Work in the cloud.](assets/cloud.png)

**1　Install once.** Paste this into Codex, then reopen the app.

```text
$skill-installer Install OpenReset from https://github.com/ill520/OpenReset/tree/main/skills/openreset
```

**2　Ask in your usual chat.** No manual switch to Cloud is needed. Start with one project.

```text
$openreset Help one Python project. Show me the patch and test results first.
```

**3　Review the result.** Keep the cloud thread ID. Read the diff, reproduction steps and test evidence before authorizing a PR.

| Goal | Try this in the same chat |
| --- | --- |
| Check connectivity | `$openreset Only test the cloud connection. No project work.` |
| Customize selection | `$openreset Help 3 Go projects with up to 20 stars, maintained for a year and active in the last 30 days.` |
| Follow up | `$openreset Show progress` · `$openreset Pause` · `$openreset Continue` |
| Submit a reviewed patch | `$openreset Open a PR for the patch I just approved. Follow the project's contribution rules.` |

> **Before you start**　Local dispatch requires Python 3, a signed-in Codex CLI with `codex exec --cloud` support and a runnable default cloud environment. Even a connection check uses your allowance. GitHub access depends on cloud permissions. Never paste credentials into chat.

## How contributions work

![Small patches. Brighter homes.](assets/patches.png)

**Look for consistent human effort.** Defaults are 0–10 stars, at least six months between the first and latest meaningful human changes and activity within 90 days. Adjust the language, stars and either time window in your prompt. Bot updates don't count.

**Understand the issue first.** Read the maintainer's issues and guidelines, compare similar projects and community discussions, reproduce the issue and plan a small change. Report tests and gaps. Skip projects with no useful fix.

**Respect maintainers' time.** Check similar PRs and contribution markers across open, closed and merged PRs. Automatic submission requires explicit maintainer acceptance of automated PRs, user authorization and passing quality checks. Other eligible projects need individual confirmation. Skip projects that prohibit AI contributions.

**Want help with your project?** Add the GitHub topic `tokens-for-everyone` and describe a concrete need in an issue. This gives your project priority for review. We still consider maintenance, original work and the request itself. The topic alone does not authorize automated PRs.

## Cloud execution and limits

- **Dispatch**　The [launcher](skills/openreset/scripts/cloud.py) starts from an empty directory. After a readiness check it sends the [workflow](skills/openreset/references/worker.md) and your request to the same cloud thread. It does not package your working tree. Tasks already in Codex Cloud run there directly. Failed dispatch stops without local fallback.
- **Progress**　A thread ID confirms a connection. Look for an actual patch or verified PR link before counting a contribution. Check the original thread after disconnecting. Pause requests may take time. There is no always-on scheduler.
- **Budget**　The default reserve is 10%. No automatic top-ups or switching to paid APIs. Batch work pauses if usage or billing conditions cannot be verified. The reserve depends on platform data and cannot enforce an account spending cap.
- **Duplicates**　The marker `<!-- OpenReset:v1 -->` coexists with legacy OpenToken and TokensForEveryone markers. Edits and concurrent users can still cause duplicates.
- **Verified scope**　Cloud startup, thread resumption and a cloud Python command have been tested live. End-to-end third-party PRs, concurrency at scale and billing controls remain unverified.

[Offline tests](tests) · [Skill entry point](skills/openreset/SKILL.md) · [MIT license](LICENSE) · [Changelog in Chinese](README.md#开发记录)

Run `python3 -m unittest discover -s tests` for offline checks. The AI-generated artwork depicts fictional scenes. This independent community project is unaffiliated with OpenAI and is not endorsed by the person depicted.
