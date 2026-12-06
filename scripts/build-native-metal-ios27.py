#!/usr/bin/env python3
"""Build and sign the standalone NativeMetal bundle (NativeAdrenoMetalV2.bundle) for sheng on iPadOS 27.

Ported from Allenwdk/UniXNU scripts/build-native-metal-ios27.py (c0d82c0), the build of the uke port, which runs the same
bundle on iPadOS 27.0.1 (24A446). Changes for sheng: the source is this repository's drivers/NativeMetal, the SDKs default
to the installed iPhoneOS SDK, the PAC rewrite is scripts/native-metal-pac-rewrite.py (the uke tool with --retag-uuid), the
optional AIR seed targets the Adreno 740 (chip 0x43050a01) and the AIR cache worker is built only with --air-worker.
NativeMetal selects its GPU profile at run time from the chip id the kernel reports (A740, A750, A732).

The script runs from the build tree (out/<device>/.../tree/scripts), after the runtime builder has fetched the pinned
Mesa source into .cache/mesa-work and created .cache/mesa-venv. Mesa is extracted clean from its Git objects at the
NativeMetal pin; only the static compiler archives are built.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import struct
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
DEVICE = Path(os.environ.get('UNIXNU_DEVICE', ROOT))
BUNDLE = 'NativeAdrenoMetalV2'
IDENTIFIER = 'org.unixnu.NativeAdrenoMetalV2'
AIR_WORKER = 'NativeAdrenoShaderCacheWorker'
CHIP = '0x43050a01'
MESA_LIBS = (
    'freedreno/ir3/libfreedreno_ir3.a',
    'freedreno/isa/libir3encode.a',
    'freedreno/isa/libir3decode.a',
    'freedreno/common/libfreedreno_common.a',
    'compiler/nir/libnir.a',
    'compiler/isaspec/libisaspec.a',
    'compiler/libcompiler.a',
    'util/libmesa_util.a',
    'c11/impl/libmesa_util_c11.a',
    'util/libmesa_util_simd.a',
    'util/blake3/libblake3.a',
)
PAC_SYMBOLS = (
    'pthread_create', '_tlv_atexit', 'atexit', '__cxa_atexit',
    '_dyld_register_func_for_add_image', '_Unwind_Backtrace', 'dlsym',
)


def run(*args, **kwargs):
    print('+', ' '.join(str(arg) for arg in args), flush=True)
    subprocess.run([str(arg) for arg in args], check=True, **kwargs)


def read(*args):
    return subprocess.check_output([str(arg) for arg in args], text=True).strip()


def sign(path, identifier):
    run('codesign', '--force', '--sign', '-', '--pagesize', '4096', '--identifier', identifier, path)
    run('codesign', '--verify', '--strict', path)
    detail = subprocess.run(['codesign', '--display', '--verbose=4', str(path)], text=True,
                            capture_output=True, check=True).stderr
    cdhash = re.search(r'^CDHash=([a-f0-9]{40})$', detail, re.M)
    if cdhash is None or not re.search(r'^Page size=4096$', detail, re.M):
        sys.exit(f'{path} requires a 4 KiB signature and a primary CDHash')
    return cdhash[1]


def stage_air_seed(args, bundle, compiler):
    if not args.air_seed_libraries:
        return None
    if not args.air_seed_compiler:
        sys.exit('AIR seed libraries require a host NativeMetal precompiler')
    revision = re.search(r'kRevision = "([^"]+)"',
                         (compiler / 'src/air_to_nir_cabi.cpp').read_text())[1].encode()
    seed = bundle / 'air-cache'
    fc_flags = [flag for manifest in args.air_seed_fc_manifests
                for flag in ('--fc-manifest', manifest.resolve())]
    with tempfile.TemporaryDirectory(dir=bundle.parent) as directory:
        cache = Path(directory) / 'air-cache'
        reports = []
        for library in args.air_seed_libraries:
            command = (args.air_seed_compiler.resolve(), library.resolve(), '--cache-dir', cache,
                       '--chip', CHIP, '--fs-desc-set-1', *fc_flags)
            cold = json.loads(read(*command))
            warm = json.loads(read(*command))
            expected_hits = warm.get('pass_fc0', 0) + warm.get('fc_manifest_pass', 0)
            if (not expected_hits or warm['cache_hits'] != expected_hits
                    or warm['cache_stores'] or warm.get('fc_manifest_fail')):
                sys.exit(f'Cannot reproduce the precompiled AIR entries for {library}')
            with library.open('rb') as file:
                digest = hashlib.file_digest(file, 'sha256').hexdigest()
            reports.append(dict(library=library.name, sha256=digest, cold=cold, warm=warm))

        entries = sorted(cache.rglob('*.nmir3'))
        manifest = hashlib.sha256()
        for entry in entries:
            data = entry.read_bytes()
            chip, payload_size, rev_size = struct.unpack_from('<III', data, 12)
            if (data[:4] != b'NMAC' or chip != int(CHIP, 16) or payload_size != len(data) - 128
                    or data[128:128 + rev_size] != revision
                    or data[64:96].hex() != entry.stem
                    or hashlib.sha256(data[:96] + data[128:]).digest() != data[96:128]):
                sys.exit(f'AIR seed entry does not match the target compiler: {entry.name}')
            manifest.update(entry.relative_to(cache).as_posix().encode())
            manifest.update(hashlib.sha256(data).digest())
        if seed.exists():
            shutil.rmtree(seed)
        cache.rename(seed)
    return dict(entry_count=len(entries), manifest_sha256=manifest.hexdigest(), inputs=reports)


def tool(name):
    for candidate in (ROOT / '.cache/mesa-venv/bin' / name, shutil.which(name)):
        if candidate and Path(candidate).is_file():
            return Path(candidate)
    sys.exit(f'{name} is required to build the NativeMetal compiler archives')


def prepare_mesa(mesa_git, mesa_build, sdk, pin, mesa_libs):
    mesa_source = ROOT / '.cache' / ('native-metal-mesa-' + pin['mesa_commit'][:12])
    tree = read('git', '-C', mesa_git, 'rev-parse', pin['mesa_commit'] + '^{tree}')
    if tree != pin['mesa_tree']:
        sys.exit('Mesa Git object differs from the NativeMetal source pin')
    if not mesa_source.is_dir():
        mesa_source.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=mesa_source.parent) as temporary:
            staging = Path(temporary) / 'source'
            staging.mkdir()
            with subprocess.Popen(['git', '-C', str(mesa_git), 'archive', pin['mesa_commit']],
                                  stdout=subprocess.PIPE) as archive:
                run('tar', '-xf', '-', '-C', staging, stdin=archive.stdout)
                if archive.wait() != 0:
                    sys.exit('Could not extract the pinned Mesa source')
            (staging / '.unixnu-tree').write_text(tree + '\n')
            staging.rename(mesa_source)
    if (mesa_source / '.unixnu-tree').read_text().strip() != tree:
        sys.exit('Mesa source cache differs from the requested pin')

    env = dict(os.environ)
    env['PATH'] = os.pathsep.join((str(ROOT / '.cache/mesa-tools/bin'), str(ROOT / '.cache/mesa-venv/bin'), env['PATH']))
    if not (mesa_build / 'build.ninja').is_file():
        cross = mesa_build.with_suffix('.cross')
        cross.parent.mkdir(parents=True, exist_ok=True)
        clang, clangxx, ar, strip = (
            read('xcrun', '--sdk', 'iphoneos', '--find', name)
            for name in ('clang', 'clang++', 'ar', 'strip')
        )
        flags = ['-target', 'arm64e-apple-ios27.0', '-isysroot', str(sdk), '-fstack-protector-strong']
        cross.write_text(
            f"[binaries]\nc = {clang!r}\ncpp = {clangxx!r}\nobjc = {clang!r}\n"
            f"ar = {ar!r}\nstrip = {strip!r}\npkg-config = '/usr/bin/false'\n"
            "[host_machine]\nsystem = 'darwin'\ncpu_family = 'aarch64'\ncpu = 'arm64'\nendian = 'little'\n"
            "[properties]\nneeds_exe_wrapper = true\n[built-in options]\n"
            f"c_args = {[*flags, '-D_DARWIN_C_SOURCE']!r}\ncpp_args = {flags!r}\nobjc_args = {flags!r}\n"
            + ''.join(f"{lang}_link_args = {[*flags, '-Wl,-fixup_chains']!r}\n"
                      for lang in ('c', 'cpp', 'objc'))
        )
        run(tool('meson'), 'setup', mesa_build, mesa_source, '--wrap-mode=nodownload', '--cross-file', cross,
            '-Db_ndebug=true',
            '-Dgallium-drivers=', '-Dvulkan-drivers=freedreno', '-Dfreedreno-kmds=kgsl', '-Dtools=freedreno',
            '-Dplatforms=macos', '-Dglx=disabled', '-Degl=disabled', '-Dgbm=disabled',
            '-Dopengl=false', '-Dgles1=disabled', '-Dgles2=disabled', '-Dllvm=disabled',
            '-Dlibunwind=disabled', '-Dshared-glapi=disabled', '-Dxmlconfig=disabled',
            '-Dshader-cache=disabled', '-Dbuild-tests=false', '-Dvideo-codecs=', '-Dvulkan-layers=', env=env)
    options = json.loads((mesa_build / 'meson-info/intro-buildoptions.json').read_text())
    if next(option['value'] for option in options if option['name'] == 'b_ndebug') != 'true':
        sys.exit('NativeMetal iPadOS compiler requires Mesa with b_ndebug=true; choose a fresh --mesa-build path')
    # Freedreno enables the full NIR build. Only compiler archives are built and linked.
    run(tool('ninja'), '-C', mesa_build, *(f'src/{name}' for name in mesa_libs), env=env)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--header-sdk', type=Path, help='iPhoneOS SDK for headers (default: xcrun --sdk iphoneos)')
    parser.add_argument('--link-sdk', type=Path, help='iPhoneOS SDK to link against (default: the header SDK)')
    parser.add_argument('--mesa-build', type=Path, default=ROOT / 'build/native-metal-mesa-ios27-production')
    parser.add_argument('--mesa-git', type=Path, default=ROOT / '.cache/mesa-work')
    parser.add_argument('--source', type=Path, default=DEVICE / 'drivers/NativeMetal')
    parser.add_argument('--output', type=Path, default=ROOT / 'build/native-metal-ios27')
    parser.add_argument('--jobs', type=int, default=min(8, os.cpu_count() or 1))
    parser.add_argument('--air-worker', action='store_true', help='Also build the AIR cache worker (needs its launchd job)')
    parser.add_argument('--air-seed-compiler', type=Path, help='Host nm-air-precompile for this source revision')
    parser.add_argument('--air-seed-library', dest='air_seed_libraries', type=Path, action='append', default=[],
                        help='Target IPSW metallib for the optional read-only AIR seed (repeatable)')
    parser.add_argument('--air-seed-fc-manifest', dest='air_seed_fc_manifests', type=Path, action='append', default=[],
                        help='FC specialization manifest JSON/JSONL passed to nm-air-precompile (repeatable)')
    args = parser.parse_args()
    sdk = Path(read('xcrun', '--sdk', 'iphoneos', '--show-sdk-path'))
    header_sdk = (args.header_sdk or sdk).resolve()
    link_sdk = (args.link_sdk or header_sdk).resolve()
    mesa_libs = MESA_LIBS

    source = args.source.resolve()
    if not (source / 'objc' / BUNDLE / f'{BUNDLE}.mm').is_file():
        sys.exit(f'NativeMetal source missing at {source}: git submodule update --init drivers/NativeMetal')
    output = args.output.resolve()
    compiler = source / 'cpp/air-to-nir'
    pm4 = source / 'cpp/pm4-a740'
    frontend = source / 'objc' / BUNDLE
    mesa_build = args.mesa_build.resolve()
    pin = json.loads((source / 'manifests/mesa_pin.json').read_text())
    prepare_mesa(args.mesa_git.resolve(), mesa_build, link_sdk, pin, mesa_libs)
    mesa_info = json.loads((mesa_build / 'meson-info/meson-info.json').read_text())
    mesa_source = Path(mesa_info['directories']['source'])
    if (mesa_source / '.unixnu-tree').read_text().strip() != pin['mesa_tree']:
        sys.exit('Mesa archives must be built from the pinned clean source tree')
    libs = [mesa_build / 'src' / name for name in mesa_libs]
    missing = [lib for lib in libs if not lib.is_file()]
    if missing:
        sys.exit(f'Missing Mesa compiler archive: {missing[0]}')

    output.mkdir(parents=True, exist_ok=True)
    bundle = output / f'{BUNDLE}.bundle'
    if bundle.exists():
        shutil.rmtree(bundle)
    bundle.mkdir()
    target = ['-target', 'arm64e-apple-ios27.0']
    clang = ['xcrun', '--sdk', 'iphoneos', 'clang']
    clangxx = ['xcrun', '--sdk', 'iphoneos', 'clang++']
    base = [*target, '-isysroot', header_sdk, '-O2', '-fstack-protector-strong']
    local_includes = [
        '-I', source / 'schema/include', '-I', compiler / 'include', '-I', pm4 / 'include',
        '-I', pm4 / 'third_party/mesa-registers/generated',
    ]
    mesa_includes = []
    for parent, paths in (
        (mesa_source, ('include', 'src', 'src/compiler', 'src/compiler/nir', 'src/freedreno',
                       'src/freedreno/common', 'src/freedreno/ir3')),
        (mesa_build, ('src', 'src/compiler', 'src/compiler/nir', 'src/freedreno/ir3', 'src/freedreno/isa')),
    ):
        for path in paths:
            mesa_includes.extend(('-isystem', parent / path))
    air_flags = [
        '-DNM_AIR_HAS_MESA=1', '-DNDEBUG', '-DUTIL_ARCH_LITTLE_ENDIAN=1', '-DUTIL_ARCH_BIG_ENDIAN=0',
        '-DHAVE_PTHREAD=1', '-DHAVE_TIMESPEC_GET=1', '-DHAVE_STRUCT_TIMESPEC=1', *mesa_includes,
    ]
    frontend_flags = ['-fobjc-arc', '-Wno-deprecated-declarations']
    compiler_sources = sorted((compiler / 'src').glob('*.cpp'))
    files = [
        *((path, air_flags) for path in compiler_sources),
        *((path, []) for path in sorted((pm4 / 'src').glob('*.cpp'))),
        (frontend / f'{BUNDLE}.mm', frontend_flags),
    ]

    def compile_source(entry):
        path, flags = entry
        obj = output / f'{path.stem}.o'
        run(*clangxx, *base, '-std=c++20', *local_includes, *flags, '-c', path, '-o', obj)
        return obj

    with ThreadPoolExecutor(max_workers=args.jobs) as executor:
        objects = list(executor.map(compile_source, files))
    boundary = output / 'RustPacBoundary.o'
    run(*clang, *base, '-std=c11', '-c', frontend / 'RustPacBoundary.c', '-o', boundary)

    target_dir = output / 'cargo'
    env = dict(os.environ, RUSTC_BOOTSTRAP='1', IPHONEOS_DEPLOYMENT_TARGET='27.0', SDKROOT=str(link_sdk))
    run('cargo', '+1.98.0', '-Z', 'build-std=std,panic_unwind', 'build', '--locked',
        '--target', 'arm64e-apple-ios', '--target-dir', target_dir, '--release',
        '-p', 'native-metal-v2-ffi', cwd=source, env=env)
    raw_archive = target_dir / 'arm64e-apple-ios/release/libnative_metal_v2_ffi.a'
    archive = output / 'libnative_metal_v2_ffi_pac.a'
    renames = [f'--redefine-sym=_{symbol}=_nmb_pac_{symbol.lstrip("_")}' for symbol in PAC_SYMBOLS]
    run('llvm-objcopy', *renames, raw_archive, archive)

    executable = bundle / BUNDLE
    linkmap = output / f'{BUNDLE}.map'
    # The device class subclasses IOGPU's IOGPUMetalDevice, the only IOGPU symbol bound at link time. An iPhoneOS SDK without
    # the private IOGPU stub gets a text stub that exports that class from the system's IOGPU framework.
    private = link_sdk / 'System/Library/PrivateFrameworks'
    if not (private / 'IOGPU.framework').is_dir():
        private = output / 'PrivateFrameworks'
        stub = private / 'IOGPU.framework'
        stub.mkdir(parents=True, exist_ok=True)
        (stub / 'IOGPU.tbd').write_text(
            '--- !tapi-tbd\n'
            'tbd-version: 4\n'
            'targets: [ arm64e-ios ]\n'
            "install-name: '/System/Library/PrivateFrameworks/IOGPU.framework/IOGPU'\n"
            'exports:\n'
            '  - targets: [ arm64e-ios ]\n'
            '    objc-classes: [ IOGPUMetalDevice ]\n'
            '...\n')
        print(f'IOGPU: the SDK has no private IOGPU stub; using {stub}', flush=True)
    run(*clangxx, *target, '-isysroot', link_sdk, '-bundle', *objects, boundary, archive, *libs,
        '-Wl,-dead_strip', '-Wl,-fixup_chains', f'-Wl,-map,{linkmap}', '-lobjc', '-lz',
        '-F', private,
        '-framework', 'Foundation', '-framework', 'Metal', '-framework', 'IOSurface',
        '-framework', 'IOKit', '-framework', 'IOGPU', '-o', executable)
    run(sys.executable, ROOT / 'scripts/native-metal-pac-rewrite.py', executable, linkmap, archive.name, '--retag-uuid')
    run('xcrun', 'strip', '-x', executable)

    worker_source = frontend / 'UkeAirCacheWorker.mm'
    worker = output / AIR_WORKER
    worker_cdhash = None
    worker.unlink(missing_ok=True)
    if args.air_worker and worker_source.is_file():
        worker_object = compile_source((worker_source, ['-fobjc-arc']))
        air_objects = objects[:len(compiler_sources)]
        run(*clangxx, *target, '-isysroot', link_sdk, worker_object, *air_objects, *libs,
            '-Wl,-dead_strip', '-Wl,-fixup_chains', '-lobjc', '-lz', '-o', worker)
        run('xcrun', 'strip', '-x', worker)
        worker_cdhash = sign(worker, 'org.unixnu.shader-cache.worker')

    (bundle / 'Info.plist').write_bytes(plistlib.dumps({
        'CFBundleIdentifier': IDENTIFIER, 'CFBundleExecutable': BUNDLE, 'CFBundlePackageType': 'BNDL',
        'CFBundleVersion': '1', 'CFBundleShortVersionString': '1',
        'MinimumOSVersion': '27.0', 'NSPrincipalClass': f'{BUNDLE}Device',
    }))
    seed_report = stage_air_seed(args, bundle, compiler)
    identity = {
        'native_metal_commit': read('git', '-C', source, 'rev-parse', 'HEAD'),
        'mesa_commit': pin['mesa_commit'], 'mesa_tree': pin['mesa_tree'],
        'chip_id': CHIP, 'target': 'arm64e-apple-ios27.0',
        'header_sdk': header_sdk.name, 'link_sdk': link_sdk.name,
        'rust_toolchain': '1.98.0',
    }
    if seed_report is not None:
        identity['air_seed'] = seed_report
    (bundle / 'gpu-build.json').write_text(json.dumps(identity, indent=2) + '\n')
    cdhash = sign(bundle, IDENTIFIER)
    with executable.open('rb') as file:
        digest = hashlib.file_digest(file, 'sha256').hexdigest()
    trust = dict(identity, cdhash=cdhash, executable_sha256=digest)
    if worker_cdhash:
        trust['air_worker'] = dict(cdhash=worker_cdhash, sha256=hashlib.sha256(worker.read_bytes()).hexdigest())
    (output / 'trust.json').write_text(json.dumps(trust, indent=2) + '\n')
    print(f'{bundle}: CDHash {cdhash}')


if __name__ == '__main__':
    main()
