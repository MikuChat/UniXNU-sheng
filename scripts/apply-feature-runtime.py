#!/usr/bin/env python3
"""Apply the experimental Focus Pen runtime integration to the pinned core."""
import argparse
import ast
from pathlib import Path

p=argparse.ArgumentParser()
p.add_argument("--core", type=Path, required=True)
a=p.parse_args()
path=a.core / "scripts/build-boot-runtime.py"
s=path.read_text()
anchor="        # Firmware tools stage device firmware the board extracted beforehand"
block="""        if request.get('focus_pen'):
            if request['target'] != 'macos27' or addon is None:
                raise SystemExit('Focus Pen requires a macOS 27 runtime addon')
            pen = work / 'focus-pen'
            run(sys.executable, Path(request['device']) / 'scripts/build-focus-pen.py', '--out', pen)
            candidate = work / 'focus-pen-addon.bin'
            dirs = []
            for name in ('bin', 'Applications', 'Library/LaunchDaemons', 'Library/LaunchAgents'):
                if not (pen / name).is_dir():
                    raise SystemExit('Missing Focus Pen layer: ' + name)
                dirs += [name, pen / name]
            script('addon-add-dir.py', addon, candidate, *dirs)
            addon = out / 'focus-pen-addon.bin'
            candidate.replace(addon)
"""
assert s.count(anchor)==1 and "if request.get('focus_pen'):" not in s
s=s.replace(anchor,block+anchor)
old="or absent_report is not None):"
assert s.count(old)==1
s=s.replace(old,"or absent_report is not None or request.get('focus_pen')):")
ast.parse(s)
path.write_text(s)
print("Focus Pen runtime and trust enumeration integrated")
