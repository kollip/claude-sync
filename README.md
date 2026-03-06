# claude-sync

Git repos to auto-sync between multiple machines.
When merge conflicts occur, **Claude Code** resolves them intelligently — understanding both sides of the conflict and producing correct merged code.

## How it works

```
File change detected → wait for quiet period → auto commit → pull → push
                                                               ↓
                                                        conflict? → Claude Code resolves it
```

- Polls `git status` every 30s (lightweight, no API cost)
- Only calls Claude Code when a merge conflict actually occurs
- Waits for a configurable quiet period after the last change before syncing (avoids syncing mid-edit)

## Requirements

- Python 3.7+
- Git
- [Claude Code](https://docs.anthropic.com/en/docs/claude-code) CLI

## Quick start

```bash
# 1. Initialize config (creates ~/Desktop/claude-sync.json)
python claude_sync.py init

# 2. Add repos to watch
python claude_sync.py add /path/to/your/repo

# 3. Start syncing
python claude_sync.py start
```

## Commands

| Command | Description |
|---------|-------------|
| `init` | Create config file on Desktop |
| `add <path>` | Add a git repo to watch |
| `remove <path>` | Remove a repo |
| `list` | Show all watched repos and their status |
| `start` | Start the background watcher |
| `sync` | One-shot sync all repos immediately |

## Config

Default location: `~/Desktop/claude-sync.json`
Override with `-c /path/to/config.json` or `CLAUDE_SYNC_CONFIG` env var.

```json
{
  "repos": [
    {
      "path": "/path/to/repo",
      "branch": "main",
      "remote": "origin",
      "quiet_minutes": 5
    }
  ],
  "poll_interval_seconds": 30,
  "remote_pull_interval_minutes": 5
}
```

| Setting | Description | Default |
|---------|-------------|---------|
| `path` | Repository path | (required) |
| `branch` | Branch to sync | `main` |
| `remote` | Remote name | `origin` |
| `quiet_minutes` | Minutes to wait after last change | `5` |
| `poll_interval_seconds` | How often to check for changes | `30` |
| `remote_pull_interval_minutes` | How often to pull from remote | `5` |

## Multi-PC setup

1. Clone the same remote repo on both machines
2. Run `claude-sync add` and `claude-sync start` on both
3. Edit on either PC — changes auto-sync through the remote

## License

MIT
