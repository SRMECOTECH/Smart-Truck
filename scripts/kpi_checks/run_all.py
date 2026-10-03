"""Run every check_*.py and print a per-area tally. Exit 1 if any area fails."""
import glob
import os
import subprocess
import sys

here = os.path.dirname(os.path.abspath(__file__))
failed = []
for f in sorted(glob.glob(os.path.join(here, "check_*.py"))):
    r = subprocess.run([sys.executable, f], capture_output=True, text=True)
    print(f"===== {os.path.basename(f)} (exit {r.returncode})")
    print(r.stdout.rstrip())
    if r.returncode:
        failed.append(os.path.basename(f))
        if r.stderr.strip():
            print(r.stderr.strip()[-2000:])
print("FAILED:", failed or "none")
sys.exit(1 if failed else 0)
