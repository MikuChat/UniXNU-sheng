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
# A native image packages the already qualified arm64e bundle under its own
# discovery name. The old GPU bundle is not overwritten on persistent Data.
old = """                    plugin = build_plugin(request['target'])
                    extra = []
                    if prime_list is not None:
                        extra += ['--prime-list', prime_list]
                    for profile in request.get('wallpapers', []):
                        destination = work / profile
                        script('make-wallpaper-overlay.py', mount, destination, profile)
                        extra += ['--wallpaper-floating' if profile.endswith('-floating') else '--wallpaper', destination]
                    candidate = work / 'gpuaddon.bin'
                    # macOS: the plugin goes to /Library/GPUBundles (GPUBundles/ files; the kernel writes and protects them).
                    if request['target'] == 'macos27':
                        extra += ['--prefix', 'GPUBundles']
                    script('make-gpu-addon.py', '--publish', '--no-daemon', *extra, candidate,
                           env=dict(os.environ, ADRENO_PLUGIN_DIR=str(plugin)))
"""
assert s.count(old) == 1
new = """                    candidate = work / 'gpuaddon.bin'
                    if request.get('native_metal_v2'):
                        if request['target'] != 'macos27' or request.get('wallpapers'):
                            raise SystemExit('NativeMetal V2 requires the macOS profile')
                        native = Path(os.environ['UNIXNU_NATIVE_METAL_BUNDLE']).resolve()
                        run(sys.executable, Path(request['device']) / 'scripts/package-native-metal-v2-addon.py',
                            '--core-tree', ROOT, '--bundle', native, '--output', candidate,
                            '--record', out / 'native-metal-v2.json')
                    else:
""" + '\n'.join('    ' + line for line in old.splitlines() if line.strip() != "candidate = work / 'gpuaddon.bin'") + '\n'
s = s.replace(old, new)
old = "or absent_report is not None or request.get('focus_pen')):"
assert s.count(old) == 1
s = s.replace(old, "or absent_report is not None or request.get('focus_pen') or request.get('native_metal_v2')):")
ast.parse(s)
path.write_text(s)
print("Focus Pen and NativeMetal runtime addon integration applied")
