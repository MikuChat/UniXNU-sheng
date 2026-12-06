#!/usr/bin/env python3
"""sheng runtime builder: UniXNU scripts/build-boot-runtime.py, then the standalone NativeMetal bundle in the GPU addon.

board.toml [payload.runtime] names this script as its tool. It runs the shared runtime builder with the same request, so the
Data seed, the GPU addon (AdrenoMetal and Turnip) and the owner trust bundle are built as before. With native_metal = true and
target ios27 it then builds NativeAdrenoMetalV2.bundle (scripts/build-native-metal-ios27.py), adds it and its publish marker
below addons/ (the kernel shows addons/ over /System/Library/Extensions), appends its CDHash to the owner trust bundle in a new
module (UniXNU scripts/trust-append-module.py) and points generated.json at the new files.

AdrenoMetal stays in the addon: the kernel's addon mount checks NativeAdrenoMetal.bundle/Info.plist, and gpu-metal=1 on the
command line selects it again. gpu-metal=2 makes the kernel name NativeAdrenoMetalV2 as the Metal plugin
(package/GpuPowerProbe.cpp). This follows Allenwdk/UniXNU-uke scripts/package-uke-native-metal.py, which does the same to a
built uke runtime, without its AIR cache worker and launchd cache change.
"""

import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import plistlib
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
STEM = 'NativeAdrenoMetalV2'


def sha(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--request', type=Path, required=True)
    args = parser.parse_args()
    subprocess.run([sys.executable, ROOT / 'scripts/build-boot-runtime.py', '--request', args.request], check=True)
    request = json.loads(args.request.read_text())
    if not request.get('native_metal') or request.get('target') != 'ios27':
        return
    out = Path(request['output'])
    report_path = out / 'generated.json'
    generated = json.loads(report_path.read_text())
    if request.get('gpu_addon') or not generated.get('gpu_addon'):
        print('NativeMetal: the GPU addon was supplied or not built; left unchanged', flush=True)
        return

    subprocess.run([sys.executable, ROOT / 'scripts/build-native-metal-ios27.py'], check=True)
    build = ROOT / 'build/native-metal-ios27'
    bundle = build / f'{STEM}.bundle'
    metadata = json.loads((build / 'trust.json').read_text())
    if sha(bundle / STEM) != metadata['executable_sha256']:
        sys.exit('Signed NativeMetal plugin differs from its build metadata')
    info = plistlib.loads((bundle / 'Info.plist').read_bytes())
    if info['CFBundleExecutable'] != STEM or info['NSPrincipalClass'] != f'{STEM}Device':
        sys.exit('Unexpected iPadOS Metal discovery identifiers')

    spec = importlib.util.spec_from_file_location('addon', ROOT / 'scripts/addon-add-dir.py')
    addon = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(addon)
    source_addon = Path(generated['gpu_addon'])
    baseline = addon.read(source_addon)
    if not any(name == 'addons/NativeAdrenoMetal.bundle/Info.plist' for name, _, _ in baseline):
        sys.exit('The GPU addon has no AdrenoMetal bundle; the kernel addon mount checks its Info.plist')
    kept = [(name, mode, data) for name, mode, data in baseline if not name.startswith(f'addons/{STEM}.')]
    files = kept + [(f'addons/{STEM}.publish', 0o644, b'1\n')] + [
        (f'addons/{STEM}.bundle/{path.relative_to(bundle).as_posix()}', 0o755 if path == bundle / STEM else 0o644,
         path.read_bytes())
        for path in sorted(bundle.rglob('*')) if path.is_file()]
    if len({name for name, _, _ in files}) != len(files):
        sys.exit('Duplicate addon paths')
    new_addon = out / 'gpuaddon-nativemetal.bin'
    addon.write(new_addon, files)
    if addon.read(new_addon) != files:
        sys.exit('GPU addon readback mismatch')

    source_trust = Path(generated['trust_cache'])
    new_trust = out / 'nativemetal-owner-trust.bundle'
    subprocess.run([sys.executable, ROOT / 'scripts/trust-append-module.py', source_trust, new_trust, metadata['cdhash']],
                   check=True)
    report = dict(metadata, addon=str(new_addon), addon_sha256=sha(new_addon), trust=str(new_trust),
                  trust_sha256=sha(new_trust), base_addon_sha256=sha(source_addon), base_trust_sha256=sha(source_trust),
                  addon_entries=len(files))
    (out / 'native-metal.json').write_text(json.dumps(report, indent=2) + '\n')
    generated.update(gpu_addon=str(new_addon), trust_cache=str(new_trust))
    report_path.write_text(json.dumps(generated, indent=2) + '\n')
    print(f'NativeMetal: {STEM} CDHash {metadata["cdhash"]} in {new_addon.name} and {new_trust.name}', flush=True)


if __name__ == '__main__':
    main()
