# Desktop events

Desktop events let JiuwenSwarm react to the computer: signing in, a Windows update, switching to dark mode, a low battery, sleep and wake, locking the screen, the network changing, a drive being plugged in. Each event runs your own scripts and, if you write one, a prompt that JiuwenSwarm answers in the background.

This is the Windows and macOS counterpart of Omarchy's hooks (`omarchy-hook` and `omarchy-agent-event`). The sections below describe Windows; [macOS](#macos) lists what differs there.

## Set it up

```powershell
jiuwenswarm-events install
```

This:

- creates the hook folders and sample prompts (see [Files](#files));
- registers two Task Scheduler tasks under `\JiuwenSwarm\` for your user, with no administrator rights:
  - `DesktopEvents-Listener` starts the listener at sign-in and fires `post-boot`;
  - `DesktopEvents-PostUpdate` fires `post-update` when Windows Update installs an update;
- starts the listener now.

Options:

- `--battery-threshold 15` sets the battery percentage for `battery-low` (default 10).
- `--no-start` only registers the tasks.

`jiuwenswarm-events status` shows whether the listener runs, whether the tasks are registered, and which events have hooks or a prompt. `jiuwenswarm-events uninstall` stops the listener and removes the tasks. Your hooks and prompts are kept.

## Events

| Event | Raised by | `{{argument}}` |
|---|---|---|
| `post-boot` | Signing in (the listener task starts) | empty |
| `post-update` | Windows Update event 19, through Task Scheduler | the update's title |
| `pre-update` | An update command, before it starts | empty |
| `theme-set` | Apps switching between light and dark mode | `light` or `dark` |
| `font-set` | A font command | the font name |
| `battery-low` | The battery dropping to the threshold while on battery; once per discharge | the percentage |
| `power-changed` | Unplugging or plugging in the charger | `battery` or `ac` |
| `suspend` / `resume` | Going to sleep / waking up | empty |
| `lock` / `unlock` | Locking / unlocking the screen | empty |
| `network-changed` | The connection level changing, after 3 seconds without further change | `internet`, `constrained`, `local` or `none` |
| `device-added` / `device-removed` | A USB device, or a volume with a drive letter | a USB device path such as `USB\VID_046D&PID_C52B\…`, or a drive such as `E:` |

The first six are Omarchy's hooks; `pre-update` stands in for Omarchy's `pre-refresh-pacman`. Commands raise `pre-update`, `font-set` or any event of your own with:

```powershell
jiuwenswarm-events fire font-set "JetBrains Mono"
```

An event name is lowercase letters, digits and dashes. `jiuwenswarm-events events` lists them all.

## Files

All under the data root's `profile\desktop_events\` (by default `%USERPROFILE%\.jiuwenswarm\profile\desktop_events\`):

- `hooks\<event>.d\*`: scripts run in name order each time the event fires. `.ps1`, `.py`, `.cmd`, `.bat` and `.exe` run; a name ending in `.sample` is switched off. Each script gets the argument as its first parameter and in `%JIUWENSWARM_EVENT_ARGUMENT%`, and the event name in `%JIUWENSWARM_EVENT%`. Batch files get the argument only through the environment, because cmd.exe would read `&` in a device path as a second command. A failing hook is logged and the rest still run. Each hook has 120 seconds.
- `agent-events\<event>.md`: the prompt for the event, with `{{argument}}` filled in. When it exists, JiuwenSwarm runs one headless turn with it in the background (`jiuwenswarm-process --timeout 240`, killed after 300 seconds). Install writes `<event>.md.sample` files: rename one to `<event>.md` to use it.

What happened goes to the data root's `logs\desktop_events\`:

- `events.log` has one line per event, hook and run;
- `<event>-<time>-<pid>.log` holds each prompt and JiuwenSwarm's answer.

## What a prompt may do

A prompt runs as one headless turn with nobody to answer a question, under JiuwenSwarm's own `permissions` settings in `config\config.yaml`. The defaults allow every tool, so a prompt acts with your rights: it can run commands and change files. Only what waits for a person, such as an administrator prompt, fails. The samples only read and report. If a prompt should not change anything, say so in it, or tighten the `permissions` section.

If `sandbox.enabled` is `true` with a sandbox type that cannot run commands on this machine, the turn answers but cannot run any shell or file tool.

## macOS

`jiuwenswarm-events install` works the same way, with two LaunchAgents in `~/Library/LaunchAgents/` instead of Task Scheduler tasks:

- `com.jiuwenswarm.desktop-events.listener` starts the listener at login and fires `post-boot`. Install writes it but does not load it, since loading would fire `post-boot` at once; launchd loads it at the next login, and install starts the listener now without it.
- `com.jiuwenswarm.desktop-events.post-update` watches `/Library/Receipts/InstallHistory.plist` and fires `post-update` once for each new macOS software update (entries from `softwareupdated`; App Store apps and packages are left out), with its name and version as the argument.

The listener uses the system's own notifications and needs no privacy permission:

| Event | Source |
|---|---|
| `power-changed`, `battery-low` | IOKit power-source notifications |
| `suspend` / `resume` | IOKit system power notifications |
| `lock` / `unlock` | Distributed notifications `com.apple.screenIsLocked` / `screenIsUnlocked` |
| `theme-set` | `AppleInterfaceThemeChangedNotification` |
| `network-changed` | SystemConfiguration reachability: `internet` or `none` only |
| `device-added` / `device-removed` | `USB <name>` from IOKit, or `/Volumes/<name>` when a drive mounts |

Differences from Windows:

- Hooks are `.py` files or any executable file (`chmod +x`, with a `#!` line); `.ps1`, `.cmd`, `.bat` and `.exe` do not run.
- launchd starts jobs with a bare `PATH`; install copies the `PATH` of the shell it runs in into both LaunchAgents.
- `jiuwenswarm-events stop` ends the listener with `SIGTERM`; `status` lists the sources it registered (`Listening for: power, sleep, lock, theme, network, usb, volumes`). A source that cannot be registered is logged in `events.log` and the others still run.
- For a notification from a hook or prompt, use `osascript -e 'display notification "…" with title "…"'`.

## How it works

The listener is one hidden top-level window with a message loop; it does not poll. It registers for session changes (lock/unlock), suspend/resume, the power source and battery percentage, USB device interfaces, and the network connectivity hint, and it reads `WM_SETTINGCHANGE` for the theme and volume broadcasts for drives. Each event is fired in a child process, so a slow hook never holds up the listener. There is one listener per data root.

Sign-in and Windows Update are left to Task Scheduler, which sees them whether or not the listener runs.

On macOS the listener is one process on a CoreFoundation run loop, using the same event rules. On other systems there is no listener; `jiuwenswarm-events fire` works everywhere, so a script or command can still raise events there.
