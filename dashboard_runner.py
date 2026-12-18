"""Isolate the existing runner's progress file; leave recording.py unchanged."""
import sys
from pathlib import Path
import open_profiles

if __name__ == '__main__':
    progress_path = Path(sys.argv.pop(1)).resolve()
    open_profiles.PROGRESS = progress_path
    try:
        open_profiles.main()
    except KeyboardInterrupt:
        print('Stopped. Previous progress preserved.', flush=True)
        sys.exit(130)
