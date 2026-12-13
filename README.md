# Clawd: your little desktop buddy

A tiny orange pixel critter who lives on top of your windows, walks around, wears hats, and tells you (out loud, with little chiptune noises) when your Claude Code session needs you or is done.

![Clawd's poses, hats, magic and time-out](clawd-poses.png)

## Download

**[⬇ Download Clawd.exe](https://github.com/boneless4722/clawd-desktop-buddy/releases/latest/download/Clawd.exe)** (Windows 10 or 11, about 13 MB). No install and no Python needed: save it anywhere and double-click it.

The first time, Windows may say **"Windows protected your PC"**. That's because Clawd isn't code-signed (signing costs money every year), not because anything is wrong. Click **More info → Run anyway**. You can check the download matches the release by comparing its SHA-256 (in PowerShell: `Get-FileHash Clawd.exe`) with the one listed on the [release page](https://github.com/boneless4722/clawd-desktop-buddy/releases/latest).

**Want him to start with Windows?** Right-click him → Settings → *Start with Windows*.
**Stop him:** right-click him → Quit.
**Uninstall:** untick *Start with Windows*, quit him, delete `Clawd.exe`, and delete the `%APPDATA%\Clawd` folder (his settings).

### Or run the Python version

Have Python 3 installed? Download `clawd.pyw` (or the `-python.zip` from the [releases](https://github.com/boneless4722/clawd-desktop-buddy/releases)) and double-click it. It runs without a console window and needs nothing else installed.

## What he does

- **Lives on your windows.** He walks along the taskbar and the top edges of your app windows, rides along when you drag a window, and falls off when it closes, minimizes, maximizes or gets covered.
- **Hops onto the app you switch to** (sometimes), and comments on it.
- **Follows Claude Code.** He reads your session logs in `~/.claude/projects` and tells you when:
  - a new task starts
  - Claude is working (a little "..." thought bubble floats over his head)
  - Claude **needs you**: a question, a plan, or a permission prompt. A red bubble, an alert sound, and a "!" over his head until you deal with it.
  - Claude **finishes**: a ta-da sound, a happy hop, and the first sentence of Claude's answer
- **Watches a project folder** (right-click → Watch a project folder): file saves, new git commits (with a coin sound), uncommitted-change reminders.
- **Looks after you.** He falls asleep when you're away, says welcome back, and suggests a stretch after 90 minutes.
- **Hides during fullscreen** games and videos.

## Hats

Right-click → Hats: party hat, beanie, top hat, cap, wizard hat, Santa hat, flower.

There is also a **crown**. It belongs to the person who made Clawd, and only them. It's locked to a secret key on their computer, so for everyone else it shows up as *Crown ♛ (owner only)*. Sorry. There's only one crown.

## Magic

Right-click → **Magic**, and he puts on a wizard hat, waves a wand, and casts a spell:

| Spell | What happens |
|---|---|
| Starfall | stars rain down around him |
| Teleport | poof! He vanishes and floats down somewhere else on your screen |
| Levitate | he floats up and drifts gently back down |
| Rainbow | he cycles through every colour for a few seconds |
| Hat trick | a surprise hat for 15 seconds |
| Turn into a frog | it backfires. Ribbit. (wears off after a few seconds) |

*Surprise me!* picks one at random. With *Do magic on his own* ticked he'll cast now and then by himself (more often while he's wearing the wizard hat).

## Time out

Being a bit much? Right-click → **Time out...**, optionally type what he did, and pick 1, 5 or 15 minutes.

- He sits in a little cell in a striped jumpsuit, with a countdown on the sign. No hats, no magic, no hopping on your windows.
- **He reflects.** Every so often a thought bubble shows what he's thinking about: what you told him he did, or what he remembers doing lately ("I jumped on your Chrome window 3 times. Maybe I was in the way.").
- Restarting him doesn't get him out early.
- Right-click to *Let him out* early or *Add 5 minutes*.
- **He comes out better.** He makes a promise based on what he reflected on, and goes on best behaviour for a while (at least 10 minutes) with a halo: no hopping onto windows, no app comments, no auto-magic, no babble, and only the sounds that matter (Claude alerts, finishes, commits).

## Sounds

Every sound is synthesized when he starts, so there are no sound files.

| Sound | When |
|---|---|
| Two-tone alert | Claude needs you (question, plan, permission) |
| Ta-da | Claude finished |
| Bwip | New Claude task |
| Coin | New git commit |
| Rising chime, sparkle, poof, ribbit | Casting a spell |
| Clank, sad trombone | Sent to time-out |
| Freedom fanfare, halo chime | Let out of time-out |
| Babble | He talks (turn off with *Talking blips*) |
| Boop, purr, wheee, thud, dizzy, yawn | Click, pet, pick up, throw, throw too hard, wake up |

Turn sounds off with right-click → *Sounds*.

## Controls

| Do this | He does |
|---|---|
| Click | hops, says hi |
| Double-click | status report (project, git, what Claude is up to) |
| Drag | picks him up; let go mid-swing to throw him |
| Wiggle the mouse over him | petting ♥ |
| Right-click | menu: hats, magic, time out, project folder, settings, size, nap, quit |
| Click a speech bubble | dismisses it |

## Make him say things

He listens on `http://127.0.0.1:47823`, on your machine only. It refuses requests from web pages.

```powershell
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:47823/say -ContentType 'application/json' -Body '{"text":"Build passed!","title":"CI"}'
```

### Optional: instant "Claude needs you" alerts

The log watcher already notices questions and plans right away, but it can only guess at permission prompts (after about 30 seconds). For an instant alert, add this hook to `~/.claude/settings.json` (merge it with any `hooks` you already have):

```json
{
  "hooks": {
    "Notification": [
      {
        "matcher": "permission_prompt|elicitation_dialog",
        "hooks": [
          {
            "type": "command",
            "command": "curl -s -m 2 --noproxy 127.0.0.1 -o /dev/null -X POST http://127.0.0.1:47823/hook -H \"Content-Type: application/json\" --data-binary @- || true",
            "timeout": 5
          }
        ]
      }
    ]
  }
}
```

- The `matcher` limits it to permission prompts and MCP input requests. Clawd already plays his finish sound when Claude is done, so the "waiting for your input" nudge is left out.
- `-o /dev/null` drops Clawd's reply, so Claude Code doesn't try to read it as hook output.
- `|| true` keeps it silent when Clawd isn't running.
- On Windows, Claude Code runs hooks in Git Bash, which comes with `curl`.

## Files

- `clawd.pyw`: the whole app
- `clawd-config.json`: your settings (created when you change one). Kept in `%APPDATA%\Clawd` for `Clawd.exe`, or next to `clawd.pyw` for the Python version.
- `clawd.log`: errors, if any (same folder as the settings)
- `python clawd.pyw --preview sheet.png` renders every pose and hat to an image

## Build Clawd.exe yourself

```powershell
powershell -ExecutionPolicy Bypass -File build.ps1
```

It needs Python 3. It installs [PyInstaller](https://pyinstaller.org) into a private `.build-venv` folder (not your main Python), draws the icon from Clawd's own pixel art, and puts `Clawd.exe` and the Python zip in `dist\`, with their SHA-256 hashes.

---

Fan-made and unofficial: not affiliated with or endorsed by Anthropic. Claude is a trademark of Anthropic.
