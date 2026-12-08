"""Run a family hook stage using the caller's trusted toolkit checkout."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from core.runner import entry, guarded

if __name__ == '__main__':
    if len(sys.argv) < 3 or sys.argv[1] not in ('commit', 'push'):
        print('usage: pinned_stage.py {commit,push} TOOLKIT_ROOT [stage arguments]', file=sys.stderr)
        sys.exit(2)
    stage, toolkit_root = sys.argv[1:3]
    del sys.argv[1:3]
    sys.exit(guarded(lambda: entry(stage, toolkit_root=Path(toolkit_root))))
