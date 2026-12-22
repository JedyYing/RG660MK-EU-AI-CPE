"""Coalesce identical archived Hermes crash copies when /data is low on space."""
import filecmp
import fcntl
import glob
import os
import re
import stat
import time


def deduplicate():
    seen = {}
    cutoff = time.time() - 3600
    for name in sorted(glob.glob("state.db.malformed-backup-*")):
        if not re.fullmatch(r"state.db.malformed-backup-\d{8}_\d{6}", name):
            continue
        meta = os.lstat(name)
        if not stat.S_ISREG(meta.st_mode) or meta.st_size < 1048576:
            continue
        key = (meta.st_size, meta.st_mtime_ns, meta.st_mode, meta.st_uid, meta.st_gid)
        original = seen.setdefault(key, name)
        if os.path.samefile(original, name) or meta.st_ctime > cutoff:
            continue
        if not filecmp.cmp(original, name, shallow=False):
            continue
        if os.lstat(name).st_ctime_ns != meta.st_ctime_ns:
            continue
        tmp = name + ".link." + str(os.getpid())
        os.link(original, tmp)
        try:
            os.replace(tmp, name)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)


if __name__ == "__main__":
    os.chdir("/data/hermes/.hermes")
    with open("/var/run/state-backup-dedup.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        deduplicate()
