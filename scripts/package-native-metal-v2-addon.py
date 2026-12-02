#!/usr/bin/env python3
"""Pack the qualified NativeMetal V2 bundle without replacing the old plugin.
The existing core runtime enumerates the addon's signed Mach-O CDHashes for
the owner trust cache. Keep the existing GPUBundles protection and discovery.
"""
import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import plistlib
import struct
import subprocess
import shutil
import tempfile

p = argparse.ArgumentParser(description=__doc__)
p.add_argument('--core-tree', required=True, type=Path)
p.add_argument('--bundle', required=True, type=Path)
p.add_argument('--output', required=True, type=Path)
p.add_argument('--record', required=True, type=Path)
a = p.parse_args()
bundle = a.bundle.resolve()
info = plistlib.loads((bundle / 'Contents/Info.plist').read_bytes())
exe = bundle / 'Contents/MacOS/NativeAdrenoMetalV2'
assert info['CFBundleExecutable'] == exe.name
assert info['CFBundlePackageType'] == 'BNDL'
assert info['NSPrincipalClass'] == 'NativeAdrenoMetalDevice'
assert bundle.name == 'NativeAdrenoMetalV2.bundle'
subprocess.run(['codesign', '--verify', '--strict', str(bundle)], check=True)
source_binary_sha256 = hashlib.sha256(exe.read_bytes()).hexdigest()
# The candidate archive includes link-time dSYM debug bundles. These are not
# runtime code and must not enter the addon's executable trust enumeration.
# Stage a copy, remove only debug bundles, and regenerate the resource seal.
staging = tempfile.TemporaryDirectory(prefix='native-metal-runtime-')
original = bundle
bundle = Path(staging.name) / original.name
shutil.copytree(original, bundle, symlinks=True)
removed = []
for debug in sorted(bundle.rglob('*.dSYM')):
    if debug.is_symlink() or not debug.is_dir():
        raise SystemExit('Unexpected dSYM entry: ' + str(debug))
    removed.append(debug.relative_to(bundle).as_posix())
    shutil.rmtree(debug)
exe = bundle / 'Contents/MacOS/NativeAdrenoMetalV2'
subprocess.run(['codesign', '--force', '--sign', '-', '--pagesize', '4096',
                '--identifier', info['CFBundleIdentifier'], str(bundle)], check=True)
subprocess.run(['codesign', '--verify', '--strict', str(bundle)], check=True)
subprocess.run(['codesign', '--verify', '--strict', str(exe)], check=True)
assert not list(bundle.rglob('*.dSYM'))
binary = exe.read_bytes()
magic, cpu, subtype, kind = struct.unpack_from('<4I', binary)
assert (magic, cpu, subtype & 0xffffff, kind) == (0xfeedfacf, 0x0100000c, 2, 8)
linked = subprocess.check_output(['otool', '-L', str(exe)], text=True)
for line in linked.splitlines()[1:]:
    dep = line.strip().split(' (')[0]
    if not dep.startswith(('/usr/lib/', '/System/Library/')) or any(x in dep.lower() for x in ('vulkan', 'turnip', 'metal2vulkan', 'libllvm')):
        raise SystemExit('Unexpected NativeMetal dependency: ' + dep)
spec = importlib.util.spec_from_file_location('addon_tool', a.core_tree / 'scripts/addon-add-dir.py')
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
prefix = 'GPUBundles/NativeAdrenoMetalV2.bundle/'
entries = []
for path in sorted(bundle.rglob('*')):
    if path.is_symlink():
        raise SystemExit('Unexpected symlink in native bundle: ' + str(path))
    if path.is_file():
        entries.append((prefix + path.relative_to(bundle).as_posix(), 0o755 if path == exe else 0o644, path.read_bytes()))
# The upstream NativeMetal frontend checks this exact sibling marker.
entries.append(('GPUBundles/NativeAdrenoMetal.publish', 0o644, b'1\n'))
assert not a.output.exists()
mod.write(a.output, entries)
assert mod.read(a.output) == entries
assert any(name == prefix + 'Contents/MacOS/NativeAdrenoMetalV2' for name, _, _ in entries)
record = dict(source_run=46813359416, source_artifact=15572766387,
              source_commit='87877edc491c869bff5288178ee4d6609bce562b',
              source_executable_sha256=source_binary_sha256,
              bundle_executable_sha256=hashlib.sha256(binary).hexdigest(),
              removed_debug_bundles=removed,
              addon_prefix=prefix, linked_dylibs=linked.splitlines()[1:])
a.record.write_text(json.dumps(record, indent=2) + '\n')
staging.cleanup()
print('PASS: NativeMetal V2 signed arm64e bundle packed for separate discovery; omitted debug bundles:', removed)
