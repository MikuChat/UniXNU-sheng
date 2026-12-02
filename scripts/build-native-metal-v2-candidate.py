#!/usr/bin/env python3
"""Experimental standalone NativeMetal bundle build; does not alter the boot image.
Build from the pinned NativeMetal frontend, PM4, direct AIR/NIR/IR3 compiler
and Rust FFI. Link only static Mesa compiler archives and Apple system libraries.
Fail rather than substitute the old Vulkan frontend.
"""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import plistlib
import shutil
import struct
import subprocess
import sys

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
assert capture('git','-C',native,'rev-parse','HEAD')=='87877edc491c869bff5288178ee4d6609bce562b'
assert capture('git','-C',core,'rev-parse','HEAD')=='137740473de6ce9026484f69eb3c5d1703cf77ee'
# Build the FFI archive first, so compiler setup failures still yield useful evidence.
# Follow the pinned UniXNU core's arm64e bridge build (no prebuilt Rust std
# is distributed for this target). Do not retag ordinary arm64 objects.
triple='arm64e-apple-darwin'
rust_env=dict(os.environ, RUSTC_BOOTSTRAP='1', MACOSX_DEPLOYMENT_TARGET='27.0')
run('cargo','+1.98.0','-Z','build-std=std,panic_unwind','build','--release',
    '-p','native-metal-v2-ffi','--target',triple,cwd=native,env=rust_env)
ffi=native/'target'/triple/'release/libnative_metal_v2_ffi.a'
# Fail early if Cargo produced the wrong architecture, before building Mesa.
run('xcrun','lipo','-verify_arch','arm64e',ffi)
print('Rust FFI archive architecture:',capture('xcrun','lipo','-info',ffi),flush=True)
shutil.copy2(ffi,out/ffi.name)
# Reuse the official core's Mesa source pin, patch verification and Darwin build,
# but do not link Turnip's dynamic library or the old translator.
spec=importlib.util.spec_from_file_location('unixnu_runtime',core/'scripts/build-boot-runtime.py')
rt=importlib.util.module_from_spec(spec)
spec.loader.exec_module(rt)
pins=json.loads((core/'scripts/data/adreno-compiler-inputs.json').read_text())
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
sdk=capture('xcrun','--sdk','macosx','--show-sdk-path')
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
exe.parent.mkdir(parents=True)
linkmap=out/'NativeAdrenoMetalV2.map'
run('xcrun','clang++',*common,'-std=c++20','-fobjc-arc','-Wno-deprecated-declarations','-bundle',
    *inc,'-I',air/'include',objc/'NativeAdrenoMetalV2.mm',*objs,pac,boundary,*libs,
    '-Wl,-dead_strip','-Wl,-map,'+str(linkmap),'-F',sdk+'/System/Library/PrivateFrameworks',
    '-framework','Foundation','-framework','Metal','-framework','IOSurface','-framework','IOGPU','-framework','IOKit','-lz','-lobjc','-o',exe)
run(sys.executable,core/'scripts/rust-pac-rewrite.py',exe,linkmap,pac.name)
run('strip','-x',exe)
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
print('Standalone bundle built; boot integration and hardware tests remain separate.')
