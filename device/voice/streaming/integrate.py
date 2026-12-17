"""Add the same opt-in entry to a deployed voice_assistant.py, preserving site changes."""
import ast
import os
from pathlib import Path
import shutil
import sys
import tempfile

HOOK = '''    if os.path.isfile("/data/ai_cpe/streaming/enabled"):
        from streaming.stream_wake import run
        return run(sys.modules[__name__])
'''


def integrate(path):
    old = path.read_text()
    if HOOK in old:
        return
    if old.count('def main():\n') != 1:
        raise ValueError('unexpected voice entry point')
    new = old.replace('def main():\n', 'def main():\n' + HOOK)
    ast.parse(new)
    backup = path.with_suffix('.py.pre_stream')
    with backup.open('xb') as f:
        f.write(path.read_bytes())
    shutil.copymode(path, backup)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(new.encode())
    shutil.copymode(path, f.name)
    os.replace(f.name, path)


if __name__ == '__main__':
    integrate(Path(sys.argv[1]))
