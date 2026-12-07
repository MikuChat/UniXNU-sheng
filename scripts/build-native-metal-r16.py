#!/usr/bin/env python3
"""Build the pinned NativeMetal R16 arm64e bundle and boot addon.

Compile the native frontend, PM4, the direct AIR/NIR/IR3 compiler and Rust FFI.
Link static Mesa compiler archives and Apple system libraries.
"""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import plistlib
import shutil
import struct
import subprocess
import sys

NATIVE_METAL_REVISION = 'b17c4b77bed15a6de105e2e8712ad1bd095e19e8'
CORE_REVISION = '0b0265cd6292c813ed714460579666ffc07574df'
MESA_REVISION = '85fda3b36405bcaea8bffc64aa4f2651dc90770d'

p=argparse.ArgumentParser(description=__doc__)
p.add_argument('--core',type=Path,required=True)
p.add_argument('--native',type=Path,required=True)
p.add_argument('--out',type=Path,required=True)
a=p.parse_args()
core,native,out=(x.resolve() for x in (a.core,a.native,a.out))
out.mkdir(parents=True,exist_ok=False)
def run(*cmd,**kwargs):
    print('+',' '.join(map(str,cmd)),flush=True)
    subprocess.run(list(map(str,cmd)),check=True,**kwargs)
def capture(*cmd):
    return subprocess.check_output(list(map(str,cmd)),text=True).strip()
assert capture('git', '-C', native, 'rev-parse', 'HEAD') == NATIVE_METAL_REVISION
assert capture('git', '-C', core, 'rev-parse', 'HEAD') == CORE_REVISION
# Build the FFI archive first, so compiler setup failures still yield useful evidence.
rust_target = 'arm64e-apple-darwin'
sdk = capture('xcrun', '--sdk', 'macosx', '--show-sdk-path')
cargo_target = out / 'cargo'
rust_env = dict(os.environ, RUSTC_BOOTSTRAP='1', MACOSX_DEPLOYMENT_TARGET='27.0', SDKROOT=sdk)
run('cargo', '+1.98.0', '-Z', 'build-std=std,panic_unwind', 'build', '--locked', '--release',
    '-p', 'native-metal-v2-ffi', '--target', rust_target, '--target-dir', cargo_target, cwd=native, env=rust_env)
ffi = cargo_target / rust_target / 'release/libnative_metal_v2_ffi.a'
archs = capture('xcrun', 'lipo', '-archs', ffi)
if archs != 'arm64e':
    raise SystemExit(f'NativeMetal Rust archive requires arm64e, found {archs!r}')
shutil.copy2(ffi,out/ffi.name)
# Reuse the official core's Mesa source pin, patch verification and Darwin build,
# but do not link Turnip's dynamic library or the old translator.
spec=importlib.util.spec_from_file_location('unixnu_runtime',core/'scripts/build-boot-runtime.py')
rt=importlib.util.module_from_spec(spec)
spec.loader.exec_module(rt)
pins=json.loads((core/'scripts/data/adreno-compiler-inputs.json').read_text())
assert pins['mesa']['commit'] == MESA_REVISION
mesa=core/'.cache/mesa-work'
fresh=rt.checkout(mesa,pins['mesa'])
if fresh:
    for patch in pins['patches']:
        run('git','-C',mesa,'apply',core/patch)
rt.validate_recorded_patches(core,mesa,pins)
venv=core/'.cache/mesa-venv'
if not (venv/'bin/python').is_file():
    run(sys.executable,'-m','venv',venv)
run(venv/'bin/python','-m','pip','install','-r',core/'scripts/requirements-adreno-compiler.txt')
run(sys.executable,core/'scripts/build-turnip-darwin.py','--target','macos27',cwd=core)
mb=core/'build/mesa-tu-macos27'
common=['-target','arm64e-apple-macos27.0','-isysroot',sdk,'-O2','-g','-fstack-protector-strong']
air=native/'cpp/air-to-nir'
pm4=native/'cpp/pm4-a740'
schema=native/'schema/include'
objc=native/'objc/NativeAdrenoMetalV2'
objs=[]
inc=['-I',schema,'-I',pm4/'include','-I',pm4/'third_party/mesa-registers/generated']
for src in sorted((pm4/'src').glob('*.cpp')):
    obj=out/(src.stem+'.pm4.o')
    run('xcrun','clang++',*common,'-std=c++20',*inc,'-c',src,'-o',obj)
    objs.append(obj)
flags=['-DNM_AIR_HAS_MESA=1','-DNDEBUG','-DUTIL_ARCH_LITTLE_ENDIAN=1','-DUTIL_ARCH_BIG_ENDIAN=0',
       '-DHAVE_PTHREAD=1','-DHAVE_TIMESPEC_GET=1','-DHAVE_STRUCT_TIMESPEC=1','-I',air/'include','-I',air/'src']
for sub in ('include','src','src/compiler','src/compiler/nir','src/freedreno','src/freedreno/common','src/freedreno/ir3'):
    flags+=['-isystem',mesa/sub]
for sub in ('src','src/compiler','src/compiler/nir','src/freedreno/ir3','src/freedreno/isa'):
    flags+=['-isystem',mb/sub]
for name in ('mtlb_parser','bitcode_reader','air_metadata','air_to_nir','ir3_pipeline','air_to_nir_cabi','air_cache'):
    obj=out/(name+'.air.o')
    run('xcrun','clang++',*common,'-std=c++20',*flags,'-c',air/'src'/f'{name}.cpp','-o',obj)
    objs.append(obj)
libs=[mb/x for x in ('src/freedreno/ir3/libfreedreno_ir3.a','src/freedreno/isa/libir3encode.a',
    'src/freedreno/isa/libir3decode.a','src/freedreno/common/libfreedreno_common.a',
    'src/compiler/nir/libnir.a','src/compiler/isaspec/libisaspec.a','src/compiler/libcompiler.a',
    'src/util/libmesa_util.a','src/c11/impl/libmesa_util_c11.a','src/util/libmesa_util_simd.a','src/util/blake3/libblake3.a')]
missing=[str(x) for x in libs if not x.is_file()]
if missing: raise SystemExit('Required Mesa static archives missing: '+', '.join(missing))
renames={'_pthread_create':'_nmb_pac_pthread_create','__tlv_atexit':'_nmb_pac_tlv_atexit',
         '_atexit':'_nmb_pac_atexit','___cxa_atexit':'_nmb_pac_cxa_atexit',
         '__dyld_register_func_for_add_image':'_nmb_pac_dyld_register_func_for_add_image',
         '__Unwind_Backtrace':'_nmb_pac_Unwind_Backtrace','_dlsym':'_nmb_pac_dlsym'}
objcopy=shutil.which('llvm-objcopy') or '/opt/homebrew/opt/llvm/bin/llvm-objcopy'
pac=out/'libnative_metal_v2_ffi_pac.a'
run(objcopy,*[f'--redefine-sym={k}={v}' for k,v in renames.items()],ffi,pac)
boundary=out/'RustPacBoundary.o'
run('xcrun','clang',*common,'-std=c11','-c',objc/'RustPacBoundary.c','-o',boundary)
bundle=out/'NativeAdrenoMetalV2.bundle'
exe=bundle/'Contents/MacOS/NativeAdrenoMetalV2'
# Clang can emit a dSYM next to its link output. Keep it outside the installed bundle.
linked_exe = out / exe.name
linkmap=out/'NativeAdrenoMetalV2.map'
run('xcrun','clang++',*common,'-std=c++20','-fobjc-arc','-Wno-deprecated-declarations','-bundle',
    *inc,'-I',air/'include',objc/'NativeAdrenoMetalV2.mm',*objs,pac,boundary,*libs,
    '-Wl,-dead_strip','-Wl,-map,'+str(linkmap),'-F',sdk+'/System/Library/PrivateFrameworks',
    '-framework','Foundation','-framework','Metal','-framework','IOSurface','-framework','IOGPU','-framework','IOKit','-lz','-lobjc','-o',linked_exe)
run(sys.executable,core/'scripts/rust-pac-rewrite.py',linked_exe,linkmap,pac.name)
run('strip','-x',linked_exe)
exe.parent.mkdir(parents=True)
linked_exe.rename(exe)
hdr=struct.unpack('<8I',exe.read_bytes()[:32])
assert hdr[0]==0xfeedfacf and hdr[1]==0x0100000c and hdr[2]&0xffffff==2 and hdr[3]==8, hdr
deps=capture('otool','-L',exe)
for line in deps.splitlines()[1:]:
    dep=line.strip().split(' (')[0]
    if not dep.startswith(('/usr/lib/','/System/Library/')) or any(x in dep.lower() for x in ('vulkan','turnip','metal2vulkan','libllvm')):
        raise SystemExit('Unexpected runtime dependency: '+dep)
(bundle/'Contents/Info.plist').write_bytes(plistlib.dumps(dict(CFBundleIdentifier='org.unixnu.NativeAdrenoMetalV2',
    CFBundleName='NativeAdrenoMetalV2',CFBundleExecutable=exe.name,CFBundlePackageType='BNDL',
    CFBundleVersion='1',CFBundleShortVersionString='0.1.0',LSMinimumSystemVersion='27.0',
    NSPrincipalClass='NativeAdrenoMetalDevice')))
run('codesign','--force','--sign','-','--pagesize','4096','--identifier','org.unixnu.NativeAdrenoMetalV2',bundle)
run('codesign','--verify','--strict',bundle)
(out/'linked-dylibs.txt').write_text(deps+'\n')

spec = importlib.util.spec_from_file_location('addon_tool', core / 'scripts/addon-add-dir.py')
addon = importlib.util.module_from_spec(spec)
spec.loader.exec_module(addon)
prefix = 'GPUBundles/NativeAdrenoMetalV2.bundle/'
entries = []
for path in sorted(bundle.rglob('*')):
    if path.is_symlink():
        raise SystemExit(f'Unexpected symlink in signed NativeMetal bundle: {path}')
    if path.suffix == '.dSYM':
        raise SystemExit(f'Unexpected debug symbols in signed NativeMetal bundle: {path}')
    if path.is_file():
        mode = 0o755 if path == exe else 0o644
        entries.append((prefix + path.relative_to(bundle).as_posix(), mode, path.read_bytes()))
entries.append(('GPUBundles/NativeAdrenoMetal.publish', 0o644, b'1\n'))
packed = out / 'native-metal-r16-addon.bin'
gpu = out / 'gpu.bin'
addon.write(gpu, entries)
assert addon.read(gpu) == entries

# A supplied GPU addon bypasses the stock runtime's GPU, APFS shim and HAL
# assembly. Add the same APFS and audio files before the runtime owner-trust pass.
with_shims = rt.build_boot_shims(out, gpu)
audio = out / 'audio'
device = Path(__file__).resolve().parents[1]
run(sys.executable, device / 'scripts/build-sheng-audio-hal.py', audio, 'arm64e-apple-macos27.0')
run(sys.executable, core / 'scripts/addon-add-dir.py', with_shims, packed,
    'Library/Audio/Plug-Ins/HAL/ShengAudio.driver', audio / 'ShengAudio.driver')
files = {name: body for name, _, body in addon.read(packed)}
for name, _, body in entries:
    assert files[name] == body, name
assert files['bootshim/apfs_boot_util'][:4] == b'\xcf\xfa\xed\xfe'
assert files['Library/Audio/Plug-Ins/HAL/ShengAudio.driver/Contents/MacOS/ShengAudio'][:4] == b'\xcf\xfa\xed\xfe'
record = {
    'native_metal_revision': NATIVE_METAL_REVISION,
    'core_revision': CORE_REVISION,
    'mesa_revision': MESA_REVISION,
    'executable_sha256': hashlib.sha256(exe.read_bytes()).hexdigest(),
    'addon_sha256': hashlib.sha256(packed.read_bytes()).hexdigest(),
    'linked_dylibs': deps.splitlines()[1:],
}
(out / 'native-metal-r16.json').write_text(json.dumps(record, indent=2) + '\n')
print('NativeMetal R16 signed arm64e bundle packed and verified.')
