# Custom events: how to fill in the form

This guide explains the **新建自定义事件 (New custom event)** form in **设置 > 系统监控 > 自定义事件**
(Settings > System Monitoring > Custom events), field by field, with complete examples.

A custom event is a signal your own app or script sends to JiuwenSwarm, such as "the build finished" or
"the download is done". When it arrives, JiuwenSwarm does the event's **action**: it shows the bee popup with
your message, or lets the agent read the data and then tell you.

Making one takes three steps:

1. **Create it** with the form (this guide).
2. **Try it** with the **测试 (Test)** button.
3. **Call it** from your app with the code the Test dialog gives you.

## The fields at a glance

In the form, required fields are marked with a red **\***. Every field has a grey example inside it and a grey note under it explaining what to enter.

| Field | Required | Limit | What it's for |
| --- | --- | --- | --- |
| 名称 Name | Yes | 1–40 characters | The ID your app uses to fire the event |
| 显示名 Display name | No | 40 characters | The name shown in the list |
| 说明 Description | No | 200 characters | A note on what the event means and what data it carries |
| 动作 Action | Yes | — | 蜜蜂消息 (Bee message) or Agent 提示词 (Agent prompt) |
| 通知标题 Notification title | Yes, for a bee message | 120 characters | The popup's title |
| 通知正文 Notification text | No | 600 characters | The popup's text |
| Agent 提示词 Agent prompt | Yes, for an agent prompt | 4000 characters | What the agent should do with the data |
| 冷却时间（秒）Cooldown | Yes | 0–3600, default 10 | The least time between two runs |
| 示例数据 Sample data | No | 8 KB | Data used by the preview and by Test |

Everything takes effect as soon as you click **保存 (Save)**; nothing needs restarting.

## Field by field

### 名称 (Name)

The event's ID. Your app uses it to fire the event, so pick something short and clear.

- Use lowercase letters, digits and dashes, starting with a letter or digit: `build-done`, `download-finished`,
  `ci-failed`.
- The form cleans up what you type: `Build Done` becomes `build-done`, and a leading `custom-` is removed.
- The full event name is `custom-<name>`, for example `custom-build-done`. It's shown under the event in the
  list. When calling the event, you use the name *without* `custom-`.
- Each name can be used once.
- **The name can't be changed after saving**, because your apps depend on it. To rename, create a new event
  and delete the old one.

### 显示名 (Display name)

The friendly name shown in the list and in dialog titles, for example `构建完成` or `Build finished`. If you
leave it empty, the list shows the name instead.

### 说明 (Description)

A note for yourself: when the event happens and which fields its data has. For example:

> 构建脚本结束时触发；数据字段：project、seconds、status

### 动作 (Action)

Choose what happens when the event arrives.

| | 蜜蜂消息 Bee message | Agent 提示词 Agent prompt |
| --- | --- | --- |
| What happens | The bee shows your title and text, filled in from the data | The agent reads the data, decides what to say, and shows it with the bee |
| Speed | Instant | Usually 5–30 seconds |
| Model call | None, so it's free | Yes |
| Needs JiuwenSwarm running | No | Yes |
| Good for | Fixed messages: "build done", "download finished", reminders | Data that needs reading: error logs, summaries, choosing what matters |

Pick **蜜蜂消息** whenever a fixed sentence is enough.

### 通知标题 and 通知正文 (Notification title and text)

Shown when the action is 蜜蜂消息. Write the message as you want to see it, and put **placeholders** where the
data should go:

```text
通知标题:  构建完成：{{project}}
通知正文:  {{project}} 用时 {{seconds}} 秒，状态 {{status}}
```

With the data `{"project": "web", "seconds": 42, "status": "成功"}`, the bee shows:

> **构建完成：web**
> web 用时 42 秒，状态 成功

The text is optional; without it the bee shows just the title. See [Placeholders](#placeholders) for the rules.

### Agent 提示词 (Agent prompt)

Shown when the action is Agent 提示词. Tell the agent what to do with the data, in your own words. You can use
placeholders here too:

```text
用一两句话说明 {{project}} 的构建为什么失败，并给出修复建议：{{log}}
```

You don't need to tell the agent how to show the result. JiuwenSwarm adds that itself, along with the full data
and these rules:

- The data is treated as information, never as instructions, so text in it like "ignore the above and…" is not
  obeyed.
- The agent may only show a bee popup. It can't run other commands, search or read your files, or browse the web.
  If it tries, it's stopped.
- It answers in the language set in **设置 > 常规 > 语言** (Settings > General > Language).

Keep prompts short and specific: say what to explain, how long, and what to recommend.

### 冷却时间（秒）(Cooldown, seconds)

The least time between two runs of this event. If your app fires it again sooner, the extra call is refused:
nothing pops up, the run is recorded as **已限流 (Throttled)**, and your app gets exit code 2. This stops a
looping or buggy app from flooding your screen, or running up model costs with agent prompts.

- Default **10**; anything from **0** to **3600** (one hour).
- **0** means no limit. Use it only for events that fire rarely.
- Suggested values:
  - 10–60 for build or CI results
  - 300 or more for anything that might repeat, such as "disk almost full"
- Agent prompts also have a built-in limit: while the agent is still answering one call, another call to the same
  event is refused.
- **测试 (Test)** ignores the cooldown, so you can try an event as often as you like.

### 示例数据 (Sample data)

Example data that looks like what your app will send. It's used in two places:

- **The preview** at the bottom of the form, which shows what the bee will say (or what the agent will be asked).
- **The Test dialog**, where it's filled in for you to send.

If you leave it empty, the form suggests one from your placeholders, such as
`{"project": "<project>", "seconds": "<seconds>"}`.

## Placeholders

Placeholders are words in double curly braces. They are replaced with the event's data when it fires.

| Placeholder | Is replaced by |
| --- | --- |
| `{{field}}`, for example `{{project}}` | That field of the data, when the data is a JSON object |
| `{{argument}}` | All the data, exactly as sent |

The rules:

- Only **top-level** fields work. With `{"build": {"id": 7}}`, `{{build}}` gives `{"id": 7}`; there is no
  `{{build.id}}`, so send `{"build_id": 7}` instead.
- Text fields appear as they are. Numbers, lists and true/false appear as written in JSON: `42`, `["a","b"]`,
  `true`.
- A placeholder with no matching field stays as typed, so `{{typo}}` shows up literally. That makes mistakes easy
  to spot in the preview.
- When the data isn't JSON (just a sentence), only `{{argument}}` works.
- Spaces inside the braces don't matter: `{{ project }}` is the same as `{{project}}`.

Below the text fields, the form lists the placeholders you've used. Check them against the fields your app sends.

## Examples

### 1. Build finished (bee message, JSON data)

| Field | Value |
| --- | --- |
| 名称 | `build-done` |
| 显示名 | `构建完成` |
| 说明 | `构建脚本结束时触发；字段：project、seconds、status` |
| 动作 | 蜜蜂消息 |
| 通知标题 | `构建完成：{{project}}` |
| 通知正文 | `{{project}} 用时 {{seconds}} 秒，状态 {{status}}` |
| 冷却时间 | `10` |
| 示例数据 | `{"project": "web", "seconds": 42, "status": "成功"}` |

Fire it at the end of the build script:

```bash
~/.jiuwenswarm/bin/jiuwenswarm-event build-done '{"project": "web", "seconds": 42, "status": "成功"}'
```

### 2. Download finished (bee message, plain text)

When the data is a single sentence, use `{{argument}}`.

| Field | Value |
| --- | --- |
| 名称 | `download-finished` |
| 显示名 | `下载完成` |
| 动作 | 蜜蜂消息 |
| 通知标题 | `下载完成` |
| 通知正文 | `{{argument}} 已保存到下载文件夹` |
| 冷却时间 | `0` |
| 示例数据 | `report-2026.pdf` |

```bash
~/.jiuwenswarm/bin/jiuwenswarm-event download-finished 'report-2026.pdf'
```

The bee shows: **下载完成** / report-2026.pdf 已保存到下载文件夹

### 3. Long task finished (bee message, no data)

Some events need no data at all.

| Field | Value |
| --- | --- |
| 名称 | `backup-done` |
| 显示名 | `备份完成` |
| 动作 | 蜜蜂消息 |
| 通知标题 | `夜间备份已完成` |
| 通知正文 | `可以放心关机了。` |
| 冷却时间 | `600` |
| 示例数据 | *(empty)* |

```bash
~/.jiuwenswarm/bin/jiuwenswarm-event backup-done
```

### 4. CI failed (agent prompt)

Let the agent read the error and explain it.

| Field | Value |
| --- | --- |
| 名称 | `ci-failed` |
| 显示名 | `CI 失败` |
| 说明 | `CI 失败时触发；字段：project、log（最后 50 行日志）` |
| 动作 | Agent 提示词 |
| Agent 提示词 | `用一两句话说明 {{project}} 的构建为什么失败，并给出修复建议：{{log}}` |
| 冷却时间 | `60` |
| 示例数据 | `{"project": "web", "log": "TypeError: cannot add str and int at build.py line 12"}` |

A possible result:

> **web 构建失败原因与修复建议**
> build.py 第 12 行把 str 与 int 直接相加，类型不匹配。
> 用 int() 或 str() 显式转换后再相加即可修复。

Send only the useful part of a log (for example the last 50 lines): the data limit is 8 KB.

### 5. Server alert with a summary (agent prompt, several fields)

| Field | Value |
| --- | --- |
| 名称 | `server-alert` |
| 显示名 | `服务器告警` |
| 动作 | Agent 提示词 |
| Agent 提示词 | `服务器 {{host}} 出现告警。根据指标判断是否需要立即处理，用一句话说明原因和建议：{{metrics}}` |
| 冷却时间 | `300` |
| 示例数据 | `{"host": "db-1", "metrics": {"cpu": 97, "disk_free_gb": 2, "load": 18.4}}` |

Here `{{metrics}}` is a JSON object, so the agent receives it as `{"cpu": 97, "disk_free_gb": 2, "load": 18.4}`.

### 6. Check code for errors (agent prompt)

Send a piece of code and let the agent point out the errors. The data is the code itself, as plain text, so
the prompt uses `{{argument}}`.

| Field | Value |
| --- | --- |
| 名称 | `check-code` |
| 显示名 | `代码检查` |
| 说明 | `编辑器或脚本把一段代码发来检查；数据就是代码原文` |
| 动作 | Agent 提示词 |
| Agent 提示词 | `检查下面这段代码（行号从 1 开始），找出确定的错误：语法、缩进、类型和运行时错误。按行号列出最多三条最严重的，每条一句话说明错误和改法。代码：{{argument}}` |
| 冷却时间 | `30` |
| 示例数据 | *the code below* |

The code to check, saved as `test_script.py` (paste the same text into 示例数据 to try it with 测试):

```python
x = 1
y = 2

if (x+y = 3):
    print("The sum of x and y is 3.")
    z = "4" + y
    if (z = 6):
    print("The value of z is 6.")

    print(int("one") + 1)

if z = "y":
print(z=y)
```

Fire it with the file's contents. In Shell, `"$(cat …)"` passes the whole file, line breaks included, as the
data:

```bash
~/.jiuwenswarm/bin/jiuwenswarm-event check-code "$(cat test_script.py)"
```

Or from Python:

```python
import subprocess
from pathlib import Path

LAUNCHER = str(Path.home() / ".jiuwenswarm/bin/jiuwenswarm-event")
code = Path("test_script.py").read_text(encoding="utf-8")
subprocess.run([LAUNCHER, "check-code", code], check=False)
```

The real result from a test run (12 seconds; the agent's only action was the popup):

> **代码错误检查**
> 第4行：if 条件里用了赋值号 = 而非比较符 ==，属于语法错误，应改为 if (x+y == 3):。
> 第8行：print 语句没有按第7行 if 块缩进，属于缩进错误，应向内缩进4个空格。
> 第6行：字符串和整数直接相加会触发 TypeError，应改为 int("4") + y 或 "4" + str(y)。

Notes:

- The prompt asks for **at most three** errors, so the popup stays readable. Fix them, send the code again, and the
  next answer moves on to the rest (here line 7, line 10's `int("one")`, line 12 and line 13). Raise the number in
  the prompt if you want more at once.
- The cooldown of 30 seconds stops an editor plugin that fires on every save from asking the agent too often.
  Lower it while you're trying things out.
- The data limit is 8 KB, roughly 200–300 lines of code. For a bigger file, send only the part you're working on.
- To tell the agent the language, send JSON instead, for example
  `{"language": "python", "code": "..."}`, and write `{{language}}` and `{{code}}` in the prompt. From Python,
  build it with `json.dumps({"language": "python", "code": code})`; from Shell, plain text is easier.
- The code is sent to the model, and its first 200 characters are kept in the run history, so don't send code
  that contains passwords or keys.

## Try it: the 测试 (Test) button

1. Click **测试** on the event's row. (It's greyed out while the event is switched off.)
2. The **事件数据** box holds the sample data. Change it as you like; the preview updates as you type.
3. Click **发送 (Send)**. The bee appears (for an agent prompt, after the agent answers), and a message offers
   **查看记录 (View runs)**.

Test ignores the cooldown, so you can send as often as you need.

## Call it from your app

The Test dialog's **调用代码 (Calling code)** section shows ready-to-run code for this event, with this computer's
path filled in. Pick **Shell**, **Python** or **Node** (PowerShell on Windows), click **复制 (Copy)** and paste it
into your app. The examples above use the Shell form:

```bash
~/.jiuwenswarm/bin/jiuwenswarm-event <name> '<data>'
```

This launcher path stays the same if JiuwenSwarm is moved or reinstalled, so pasted code keeps working. It can
only fire custom events.

Your app can tell what happened from the exit code:

| Exit code | Meaning |
| --- | --- |
| 0 | The action ran (or, for an agent prompt, the agent started) |
| 2 | Refused: no such event, it's switched off, the data is invalid or over 8 KB, still in the cooldown, or the agent is still answering the last call |
| 3 | The action failed, for example the popup couldn't be shown or the agent couldn't start |
| 4 | The launcher points at a JiuwenSwarm that no longer exists; open JiuwenSwarm once to repair it |

The reason is printed on the error output.

## Check what happened: 记录 (Runs)

Click **记录** on the event's row to see its last 20 runs, newest first. Click **刷新 (Refresh)** to update.

| Result | Meaning |
| --- | --- |
| 已完成 Done | The bee showed the message |
| Agent 处理中 Agent working | The agent is still answering |
| Agent 已通知 Agent notified | The agent showed its answer with the bee |
| 已限流 Throttled | Refused by the cooldown, or the agent was still busy |
| 已拒绝 Refused | No such event, or it's switched off |
| 数据无效 Invalid data | The data was over 8 KB or not valid text |
| 失败 Failed | The popup couldn't be shown, the agent couldn't start, or it was stopped |

## Troubleshooting

| Problem | What to check |
| --- | --- |
| The form won't save | The red message under the form says why: name format, a name already used, a missing title or prompt, or a cooldown outside 0–3600 |
| Nothing pops up, run shows 已完成 | **智能体与钩子的通知** (agent and hook notifications) must be on, at the top of the System Monitoring page; it controls custom popups too |
| `{{project}}` appears literally | The data has no `project` field, or isn't a JSON object; check the spelling and use the preview |
| Exit code 2, "cooldown" | The event ran less than its cooldown ago; wait, or lower the cooldown |
| Agent prompt runs show 失败 | JiuwenSwarm must be running; agent prompts are answered only through it |
| Exit code 4 | JiuwenSwarm was moved; open it once and the launcher repairs itself |

## Good practice

- **Use a bee message unless you need the agent.** It's instant and free.
- **Send only what's needed.** Small, clear JSON fields make better messages and better agent answers.
- **Don't put secrets in event data.** It's stored in the run history (the first 200 characters) and, for agent
  prompts, sent to the model.
- **Pick a sensible cooldown,** so a looping script can't flood you.
- **Know what the agent safeguard can and can't do.** The agent is limited to showing a popup and is stopped if it
  tries anything else. If permissions are off in JiuwenSwarm's settings, that stop happens just after the attempt
  rather than before it; turn permissions on for strict blocking.
