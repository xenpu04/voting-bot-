"""Prepare the Railway runtime volume, then drop to the bot user."""
from __future__ import annotations

import os
import pwd
import sys
from pathlib import Path

RUNTIME_DIR = Path("/app/runtime_cache")
BOT_USER = "botuser"


def _chown_tree(path: Path, uid: int, gid: int) -> None:
    path.mkdir(parents=True, exist_ok=True)
    for current, directories, files in os.walk(path, topdown=True, followlinks=False):
        entries = [Path(current), *(Path(current) / name for name in directories + files)]
        for entry in entries:
            try:
                if entry.is_symlink():
                    continue
                info = entry.stat(follow_symlinks=False)
                if info.st_uid != uid or info.st_gid != gid:
                    os.chown(entry, uid, gid, follow_symlinks=False)
            except FileNotFoundError:
                # Ignore a concurrently removed temporary file.
                continue


def main() -> None:
    if len(sys.argv) < 2:
        raise SystemExit("No application command was supplied.")

    user = pwd.getpwnam(BOT_USER)
    if os.geteuid() == 0:
        _chown_tree(RUNTIME_DIR, user.pw_uid, user.pw_gid)
        os.setgroups([])
        os.setgid(user.pw_gid)
        os.setuid(user.pw_uid)
    elif not os.access(RUNTIME_DIR, os.W_OK):
        raise SystemExit("Runtime volume is not writable by the bot user.")

    os.execvp(sys.argv[1], sys.argv[1:])


if __name__ == "__main__":
    main()
