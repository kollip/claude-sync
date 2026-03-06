#!/usr/bin/env python3
"""
claude-sync: Auto-sync git repos between machines.
Merge conflicts are intelligently resolved by Claude Code.

Usage:
    claude-sync init                  Create config file
    claude-sync add <path>            Add a repo to watch
    claude-sync remove <path>         Remove a repo from watch list
    claude-sync list                  Show watched repos
    claude-sync start                 Start watching & syncing
    claude-sync sync                  One-shot sync all repos
"""

import json
import subprocess
import sys
import time
import os
import signal
import argparse
import hashlib
from datetime import datetime, timedelta
from pathlib import Path

# --- Config ---

DEFAULT_CONFIG_PATH = os.path.join(os.path.expanduser("~"), "Desktop", "claude-sync.json")

DEFAULT_CONFIG = {
    "repos": [],
    "poll_interval_seconds": 30,
    "remote_pull_interval_minutes": 5,
}

DEFAULT_REPO = {
    "branch": "main",
    "remote": "origin",
    "quiet_minutes": 5,
}


def get_config_path(args_config=None):
    """Resolve config path: CLI arg > env var > default."""
    if args_config:
        return args_config
    return os.environ.get("CLAUDE_SYNC_CONFIG", DEFAULT_CONFIG_PATH)


def load_config(config_path):
    if not os.path.exists(config_path):
        return None
    with open(config_path, "r", encoding="utf-8") as f:
        return json.load(f)


def save_config(config_path, config):
    os.makedirs(os.path.dirname(config_path) or ".", exist_ok=True)
    with open(config_path, "w", encoding="utf-8") as f:
        json.dump(config, f, indent=2, ensure_ascii=False)
    print(f"Config saved: {config_path}")


# --- Logging ---

class Colors:
    RESET = "\033[0m"
    GREEN = "\033[32m"
    YELLOW = "\033[33m"
    RED = "\033[31m"
    CYAN = "\033[36m"
    DIM = "\033[2m"


def log(repo_path, msg, color=Colors.RESET):
    name = os.path.basename(repo_path)
    timestamp = datetime.now().strftime("%H:%M:%S")
    print(f"{Colors.DIM}{timestamp}{Colors.RESET} [{Colors.CYAN}{name}{Colors.RESET}] {color}{msg}{Colors.RESET}")


def log_global(msg, color=Colors.RESET):
    timestamp = datetime.now().strftime("%H:%M:%S")
    print(f"{Colors.DIM}{timestamp}{Colors.RESET} {color}{msg}{Colors.RESET}")


# --- Git helpers ---

def run_git(repo_path, *args):
    """Run a git command and return (success, stdout, stderr)."""
    cmd = ["git", "-C", repo_path] + list(args)
    result = subprocess.run(cmd, capture_output=True, text=True)
    return result.returncode == 0, result.stdout.strip(), result.stderr.strip()


def is_git_repo(path):
    return os.path.isdir(os.path.join(path, ".git"))


def get_changes(repo_path):
    ok, out, _ = run_git(repo_path, "status", "--porcelain")
    if not ok or not out:
        return []
    return [line.strip() for line in out.splitlines() if line.strip()]


def get_conflicted_files(repo_path):
    ok, out, _ = run_git(repo_path, "diff", "--name-only", "--diff-filter=U")
    if not ok or not out:
        return []
    return [f.strip() for f in out.splitlines() if f.strip()]


def get_current_branch(repo_path):
    ok, out, _ = run_git(repo_path, "rev-parse", "--abbrev-ref", "HEAD")
    return out if ok else None


def get_remote_url(repo_path, remote="origin"):
    ok, out, _ = run_git(repo_path, "remote", "get-url", remote)
    return out if ok else None


# --- Core sync logic ---

def auto_commit(repo_path):
    run_git(repo_path, "add", "-A")
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    ok, _, _ = run_git(repo_path, "commit", "-m", f"auto-sync {timestamp}")
    if ok:
        log(repo_path, "Committed local changes", Colors.GREEN)
    return ok


def resolve_conflicts_with_claude(repo_path, conflicted_files):
    files_str = "\n".join(conflicted_files)
    prompt = (
        f"You are in the git repo at: {repo_path}\n"
        f"The following files have git merge conflicts:\n{files_str}\n\n"
        "Read each conflicted file, understand both sides of the conflict, "
        "and resolve them by editing the files to produce correct merged code. "
        "Remove all conflict markers (<<<<<<< ======= >>>>>>>). "
        "Preserve the intent of both changes where possible."
    )

    log(repo_path, f"Calling Claude Code to resolve {len(conflicted_files)} conflict(s)...", Colors.YELLOW)

    try:
        result = subprocess.run(
            ["claude", "-p", "--max-turns", "20", prompt],
            capture_output=True,
            text=True,
            cwd=repo_path,
            timeout=300,
        )
        if result.returncode == 0:
            log(repo_path, "Claude resolved conflicts", Colors.GREEN)
            return True
        else:
            log(repo_path, f"Claude failed: {result.stderr[:200]}", Colors.RED)
            return False
    except subprocess.TimeoutExpired:
        log(repo_path, "Claude timed out (300s)", Colors.RED)
        return False
    except FileNotFoundError:
        log(repo_path, "claude CLI not found. Install: https://docs.anthropic.com/en/docs/claude-code", Colors.RED)
        return False


def sync_repo(repo_path, branch, remote):
    """Full sync: commit local -> pull remote -> resolve conflicts -> push."""
    changes = get_changes(repo_path)
    if changes:
        auto_commit(repo_path)

    # Pull
    ok, out, err = run_git(repo_path, "pull", remote, branch, "--no-edit")

    if not ok:
        conflicted = get_conflicted_files(repo_path)
        if conflicted:
            log(repo_path, f"Merge conflict: {', '.join(conflicted)}", Colors.YELLOW)
            resolved = resolve_conflicts_with_claude(repo_path, conflicted)

            if resolved:
                remaining = get_conflicted_files(repo_path)
                if remaining:
                    log(repo_path, "Conflicts remain after Claude, aborting", Colors.RED)
                    run_git(repo_path, "merge", "--abort")
                    return False

                run_git(repo_path, "add", "-A")
                run_git(repo_path, "commit", "-m", "auto-merge: conflicts resolved by Claude Code")
                log(repo_path, "Conflict resolved and committed", Colors.GREEN)
            else:
                log(repo_path, "Could not resolve, aborting merge", Colors.RED)
                run_git(repo_path, "merge", "--abort")
                return False
        else:
            log(repo_path, f"Pull failed: {err[:200]}", Colors.RED)
            return False
    else:
        if "Already up to date" not in out:
            log(repo_path, "Pulled remote changes", Colors.GREEN)

    # Push
    ok, _, err = run_git(repo_path, "push", remote, branch)
    if ok:
        log(repo_path, "Pushed", Colors.GREEN)
    elif "Everything up-to-date" in err:
        pass
    else:
        log(repo_path, f"Push failed: {err[:200]}", Colors.RED)
        return False

    return True


# --- Watcher ---

class RepoWatcher:
    def __init__(self, config):
        self.path = os.path.normpath(config["path"])
        self.branch = config.get("branch", DEFAULT_REPO["branch"])
        self.remote = config.get("remote", DEFAULT_REPO["remote"])
        self.quiet_minutes = config.get("quiet_minutes", DEFAULT_REPO["quiet_minutes"])
        self._last_change_hash = None
        self._last_change_time = None
        self._synced = True

    def check(self, now):
        changes = get_changes(self.path)
        change_hash = hashlib.md5(str(changes).encode()).hexdigest() if changes else None

        if change_hash and change_hash != self._last_change_hash:
            self._last_change_hash = change_hash
            self._last_change_time = now
            self._synced = False
            log(self.path, f"Changes detected ({len(changes)} file(s)), waiting {self.quiet_minutes}min...")

        if (
            not self._synced
            and self._last_change_time
            and now - self._last_change_time >= timedelta(minutes=self.quiet_minutes)
        ):
            log(self.path, "Quiet period elapsed, syncing...")
            sync_repo(self.path, self.branch, self.remote)
            self._synced = True
            self._last_change_hash = None

    def pull_remote(self):
        if self._synced and not get_changes(self.path):
            ok, out, _ = run_git(self.path, "pull", self.remote, self.branch, "--no-edit")
            if ok and "Already up to date" not in out:
                log(self.path, "Pulled new remote changes", Colors.GREEN)


# --- CLI commands ---

def cmd_init(args):
    config_path = get_config_path(args.config)
    if os.path.exists(config_path):
        print(f"Config already exists: {config_path}")
        ans = input("Overwrite? [y/N] ").strip().lower()
        if ans != "y":
            return

    save_config(config_path, DEFAULT_CONFIG)
    print(f"\nNext: add repos with\n  claude-sync add <repo-path>")


def cmd_add(args):
    config_path = get_config_path(args.config)
    config = load_config(config_path)
    if config is None:
        print(f"Config not found: {config_path}")
        print("Run: claude-sync init")
        return

    path = os.path.normpath(os.path.abspath(args.path))
    if not os.path.isdir(path):
        print(f"Directory not found: {path}")
        return
    if not is_git_repo(path):
        print(f"Not a git repo: {path}")
        ans = input("Initialize git here? [y/N] ").strip().lower()
        if ans == "y":
            subprocess.run(["git", "init", path])
        else:
            return

    # Check if already added
    existing_paths = [os.path.normpath(r["path"]) for r in config["repos"]]
    if path in existing_paths:
        print(f"Already watching: {path}")
        return

    # Detect branch and remote
    branch = get_current_branch(path) or "main"
    remote_url = get_remote_url(path)

    repo_entry = {
        "path": path.replace("\\", "/"),
        "branch": branch,
        "remote": "origin",
        "quiet_minutes": 5,
    }

    config["repos"].append(repo_entry)
    save_config(config_path, config)

    status = f"branch={branch}"
    if remote_url:
        status += f", remote={remote_url}"
    else:
        print(f"  WARNING: No remote set. Run: git -C \"{path}\" remote add origin <url>")
    print(f"Added: {path} ({status})")


def cmd_remove(args):
    config_path = get_config_path(args.config)
    config = load_config(config_path)
    if config is None:
        print(f"Config not found: {config_path}")
        return

    path = os.path.normpath(os.path.abspath(args.path))
    before = len(config["repos"])
    config["repos"] = [r for r in config["repos"] if os.path.normpath(r["path"]) != path]

    if len(config["repos"]) == before:
        print(f"Not found in config: {path}")
    else:
        save_config(config_path, config)
        print(f"Removed: {path}")


def cmd_list(args):
    config_path = get_config_path(args.config)
    config = load_config(config_path)
    if config is None:
        print(f"Config not found: {config_path}")
        return

    if not config["repos"]:
        print("No repos configured.")
        print("Add one: claude-sync add <repo-path>")
        return

    print(f"Config: {config_path}")
    print(f"Poll: {config.get('poll_interval_seconds', 30)}s | Remote pull: {config.get('remote_pull_interval_minutes', 5)}min\n")

    for i, repo in enumerate(config["repos"]):
        path = repo["path"]
        exists = os.path.isdir(path)
        git = is_git_repo(path) if exists else False
        branch = repo.get("branch", "main")
        quiet = repo.get("quiet_minutes", 5)

        status = "OK" if (exists and git) else ("NOT A GIT REPO" if exists else "NOT FOUND")
        color = Colors.GREEN if status == "OK" else Colors.RED

        changes = len(get_changes(path)) if (exists and git) else 0
        change_str = f", {changes} change(s)" if changes else ""

        print(f"  {i+1}. {path}")
        print(f"     branch={branch}, quiet={quiet}min, status={color}{status}{Colors.RESET}{change_str}")


def cmd_start(args):
    config_path = get_config_path(args.config)
    config = load_config(config_path)
    if config is None:
        print(f"Config not found: {config_path}")
        print("Run: claude-sync init")
        return

    poll_interval = config.get("poll_interval_seconds", 30)
    remote_pull_interval = config.get("remote_pull_interval_minutes", 5)

    # Lock file to prevent multiple instances
    lock_path = config_path + ".lock"
    if os.path.exists(lock_path):
        try:
            with open(lock_path, "r") as f:
                pid = int(f.read().strip())
            os.kill(pid, 0)
            print(f"Another instance is already running (PID {pid})")
            print(f"If this is wrong, delete {lock_path}")
            return
        except (OSError, ValueError):
            pass

    with open(lock_path, "w") as f:
        f.write(str(os.getpid()))

    def cleanup(*_):
        try:
            os.remove(lock_path)
        except OSError:
            pass
        sys.exit(0)

    signal.signal(signal.SIGINT, cleanup)
    signal.signal(signal.SIGTERM, cleanup)

    watchers = []
    for repo_conf in config["repos"]:
        path = repo_conf["path"]
        if not is_git_repo(path):
            print(f"WARNING: Skipping {path} (not a git repo)")
            continue
        watchers.append(RepoWatcher(repo_conf))
        log(path, "Watching")

    if not watchers:
        print("No valid repos to watch.")
        cleanup()
        return

    print(f"\nclaude-sync running (poll: {poll_interval}s, remote pull: {remote_pull_interval}min)")
    print("Press Ctrl+C to stop.\n")

    last_remote_pull = datetime.now()

    try:
        while True:
            now = datetime.now()
            for w in watchers:
                w.check(now)

            if now - last_remote_pull >= timedelta(minutes=remote_pull_interval):
                for w in watchers:
                    w.pull_remote()
                last_remote_pull = now

            time.sleep(poll_interval)
    finally:
        cleanup()


def cmd_sync(args):
    """One-shot sync: commit, pull, push all repos immediately."""
    config_path = get_config_path(args.config)
    config = load_config(config_path)
    if config is None:
        print(f"Config not found: {config_path}")
        return

    for repo_conf in config["repos"]:
        path = repo_conf["path"]
        if not is_git_repo(path):
            print(f"Skipping {path} (not a git repo)")
            continue
        branch = repo_conf.get("branch", "main")
        remote = repo_conf.get("remote", "origin")
        log(path, "Syncing...")
        sync_repo(path, branch, remote)


def main():
    parser = argparse.ArgumentParser(
        prog="claude-sync",
        description="Auto-sync git repos between machines. Conflicts resolved by Claude Code.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  claude-sync init                 Create config on Desktop
  claude-sync add ~/projects/foo   Add a repo to watch
  claude-sync start                Start auto-syncing
  claude-sync sync                 One-shot sync now
  claude-sync list                 Show watched repos
""",
    )
    parser.add_argument("-c", "--config", help=f"Config file path (default: {DEFAULT_CONFIG_PATH})")

    sub = parser.add_subparsers(dest="command")

    sub.add_parser("init", help="Create config file")
    p_add = sub.add_parser("add", help="Add a repo to watch")
    p_add.add_argument("path", help="Path to git repository")

    p_rm = sub.add_parser("remove", help="Remove a repo")
    p_rm.add_argument("path", help="Path to git repository")

    sub.add_parser("list", help="Show watched repos and status")
    sub.add_parser("start", help="Start watching & auto-syncing")
    sub.add_parser("sync", help="One-shot sync all repos now")

    args = parser.parse_args()

    commands = {
        "init": cmd_init,
        "add": cmd_add,
        "remove": cmd_remove,
        "list": cmd_list,
        "start": cmd_start,
        "sync": cmd_sync,
    }

    if args.command in commands:
        commands[args.command](args)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
