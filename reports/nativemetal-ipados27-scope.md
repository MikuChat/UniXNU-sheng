# NativeMetal on iPadOS 27 (24A446): port scope

Date: 2026-12-05. Read-only assessment. Nothing was built or run on hardware.

Sources read:

| Source | Revision |
| --- | --- |
| UniXNU/NativeMetal | main b17c4b77 (2026-12-04) |
| UniXNU/Adreno740 | a8a41de8 (UniXNU f383c9fa pin, also main) |
| UniXNU/AdrenoMetal | bfb49d4e (UniXNU f383c9fa pin) |
| UniXNU scripts | f383c9fa: build-adreno-metal-plugin.py, build-boot-runtime.py, make-gpu-addon.py, rust-pac-rewrite.py |
| sheng fork | Soneoylys/UniXNU-sheng main |

## Verdict

A port is feasible. The kernel side is already in place, and most of the iOS plumbing exists in AdrenoMetal's iPadOS 27 build and can be copied. Nobody has started it: NativeMetal has no iOS target, branch or open PR, and no public build script for its bundle.

The expensive and risky part is not compiling for iOS. It is everything iPadOS's system UI needs from the plugin in backboardd (the render server, the GPU scanout copy, and the QuartzCore 24A446 settings).

The recommended first goal is narrower: NativeMetal in app processes only, with AdrenoMetal kept in backboardd.

## What already fits

- **Kernel interface.** NativeMetal opens `AGXAccelerator` with NativeAdrenoABI v2 (`rust/backend-xnu-adreno/src/abi.rs:6`). The iPadOS 27 kernel links the same Adreno740 driver as macOS (`board.toml` components, both OS profiles). Its ABI header defines methods 1–20 (`Adreno740/NativeAdrenoABI.h:14-35`).
  - Method 21 (SUBMIT_MANIFEST_FLEX) is not in Adreno740 a8a41de8. NativeMetal only uses it when the kernel advertises the flag (`backend-xnu-adreno/src/lib.rs:681`, `:753`), so it falls back.
- **Accelerator class and sandbox.** The Adreno740 accelerator is named `AGXAccelerator` so that the original sandbox profiles accept the plugin's open (`Adreno740/NativeAdrenoAccelerator.cpp:2-8`). Metal finds the plugin through `MetalPluginName`, the same route on iPadOS and macOS.
- **arm64e and pointer authentication.** UniXNU's plugin builder already has an `ios27` target: `arm64e-apple-ios27.0`, objcopy PAC renames, `rust-pac-rewrite.py`, a 4 KiB ad-hoc signature and `trust.json` (`scripts/build-adreno-metal-plugin.py:19-31, 43, 91-123, 150-191`). NativeMetal's `RustPacBoundary.c` uses the same `nmb_pac_*` wrappers, taken from that builder (`manifests/xnu_mesa_audit.json`, `macos_arm64e_pac_and_bundle`).
- **Shader compiler libraries.** NativeMetal links Mesa's IR3/NIR static libraries at the same Mesa pin (85fda3b3) that `build-turnip-darwin.py --target ios27` already builds for iPadOS 27. It needs no libLLVM.
- **Delivery without touching userdata.** On iPadOS 27 the plugin travels in the boot payload's GPU addon (`build-boot-runtime.py:326-350`, `make-gpu-addon.py --publish --no-daemon`, `ADRENO_PLUGIN_DIR`). The kernel mounts it over `/System/Library/Extensions` (sheng `zzzz-sheng-ipados27-bringup.patch`). Changing the plugin changes only boot.img. The Data seed and the flashed userdata stay the same, and booting the old boot.img restores AdrenoMetal.

## Work needed

### A. iOS bundle build (about 2–4 agent-days)

- **No bundle build to start from.** NativeMetal's macOS bundle is built with a local UniXNU branch on a VM (`xnu_mesa_audit.json`: `local/debug-package`, `scripts/build-adreno-metal-plugin.py`). No public script builds `objc/NativeAdrenoMetalV2` into a bundle.
- **Port the builder.** Write `build-native-metal-plugin.py` from UniXNU's `build-adreno-metal-plugin.py --target ios27`:
  - iphoneos SDK, flat bundle layout, `NSPrincipalClass`, `MinimumOSVersion` 27.0;
  - Rust for `aarch64-apple-ios` with the PAC rename and rewrite steps;
  - Mesa ios27 static libraries taken from the Turnip build tree;
  - codesign and `trust.json`.
- **Trust module input.** `trust.json` has fixed fields (`cdhash`, `daemon_cdhash`, `turnip_cdhash`). Check how the owner trust module reads it. A bundle without Turnip may need a small builder change.
- **CI.** Add an optional step in the fork's `package.yml` that builds the bundle and points `ADRENO_PLUGIN_DIR` at it.

### B. iOS source port (about 3–6 agent-days)

- **Rust platform gates (largest mechanical item).** 52 `cfg(target_os = "macos")` gates select the real IOKit transport and FFI paths: 45 in `native-metal-v2-ffi/src/lib.rs`, 6 in `backend-xnu-adreno/src/lib.rs`, 1 in `transport.rs`. An iOS build compiles their `not(macos)` side, which is the host mock, without any error. Each gate must also accept `ios`. `transport.rs:109` links IOKit as a framework, which the iPhoneOS SDK provides only as a stub library.
- **Device registration.** `NativeAdrenoMetalDevice : IOGPUMetalDevice` (`NativeAdrenoMetalV2.mm:1249, 9604`) is the macOS `registerAcceleratorService:` contract. AdrenoMetal's iPadOS path makes the principal class derive from `_MTLDevice` and checks the arm64e base (`AdrenoMetal/NativeAdrenoMetalPlugin.mm:56-58`, `NativeBridgeMetalFrontend.mm:7060-7068`). Port that.
- **IOKit headers.** The frontend includes `<IOKit/IOKitLib.h>` and calls `IOServiceOpen` and `IOConnectCall*` directly. The iPhoneOS SDK has no IOKit headers. AdrenoMetal resolves these functions with `dlsym` (`NativeAdrenoMetalPlugin.mm:89`).
- **Publish marker.** `nm_check_publish_marker` (`NativeAdrenoMetalV2.mm:1270`) goes up three levels for the macOS `Contents/MacOS` layout. The iOS flat bundle needs one level less, or the device never publishes.
- **Process roles.** There are 30 `WindowServer` special cases: real-time submit and completion executors, the shared shader publishing, and the fence timeouts. The iPadOS counterpart is backboardd (CARenderServer).
- **Capability answers.** NativeMetal reports `featureProfile` 10002 (Mac2) and `supportsFamily:` YES only for Common1-3, Mac1 and Mac2 (`NativeAdrenoMetalV2.mm:28230, 28650-28673`). iOS apps and games ask for `MTLGPUFamilyApple*`. AdrenoMetal answers the Apple families on iPadOS with a waiver table (`NativeBridgeMetalFrontend.mm:6137-6150, 6774, 7051`). Port those answers.
  - Imageblocks and tile shaders are not implemented in NativeMetal (no matches in `cpp/air-to-nir` or `cpp/pm4-a740`). Games that use them will still fail.
- **macOS-only pieces to leave out on iOS.**
  - The OpenGL-over-Metal broker (`kNMV2GlSel*`, `NMV2GLDrawable`, PR #66).
  - The Shader Cache app inventory.
  - Map the command buffer error code 11 to AccessRevoked on iOS, as AdrenoMetal does (`NativeBridgeMetalFrontend.mm:4732`).
- **Shader caches.** Per-process caches fall back to the process's own cache directory, which works under the app sandbox. The system-wide cache that WindowServer publishes needs an iPadOS location that app sandboxes can read, or it stays off at first.

### C. First hardware test: apps only (about 2–4 agent-days, with phone runs)

- **Split by process.** Keep AdrenoMetal in backboardd and give NativeMetal to app processes. The plugin is loaded per process, so AdrenoMetal's principal class can load a NativeMetal image from inside the bundle when the process is not backboardd and a boot-arg (for example `nm-apps=1`) is set. Otherwise it keeps its own device.
- **Separate image.** NativeMetal must be a separate Mach-O inside the bundle, with its principal class renamed. Its CDHash must go into the owner trust module too.
- **Test.** Use `fastboot boot` only, with no flashing. Install a small Metal sample app with AppSync (`appsync=1`), then real games, which must have `cryptid 0` because fairplayd is disabled.

### D. Full system: backboardd on NativeMetal (about 1–3 weeks, highest risk)

- **What it needs.** Port what AdrenoMetal does for the iPadOS system UI:
  - GPU scanout (`GpuScanoutClient.h`, `dpu-scanout=2`, `fb-gpu`);
  - the CARenderServer settings at 24A446 QuartzCore addresses (`NativeAdrenoMetalPlugin.mm:640-650`);
  - render-server QoS, wallpaper isolation, shader priming (`PrimeShaders.h`) and the PR/PRb/PRc telemetry rows.
- **Failure mode.** If any of these fails, no UI comes up. Recovery is still just booting the previous boot.img.

## Recommendation

1. **Settle what to test first.** The owner wants Metal games on iPadOS. Before investing, measure the target games on today's AdrenoMetal build. NativeMetal's numbers (Chrome about 50 fps; Minecraft 1.21.4 at 79–115 fps at 1524×1016) are from macOS 27.3 only.
2. **If AdrenoMetal is the limit,** do A, B and C as one proof. It changes only boot.img, keeps the seed, and leaves the system UI on AdrenoMetal. Expect about 1–2 weeks of agent time, including phone runs.
3. **Do D only after C runs real apps correctly.**
4. **Watch for upstream work.** UniXNU may port NativeMetal itself; check its branches and PRs before starting. Keep fork-side changes in Soneoylys repositories (no upstream PRs).

## Open checks before starting

- How the owner trust module consumes `trust.json` without `turnip_cdhash`.
- Whether `IOKit.framework` in the iPhoneOS 27 SDK exports every symbol the Rust transport links (otherwise use `dlsym`, as AdrenoMetal does).
- Whether any `MTLDevice` selectors the frontend implements exist only on macOS and break the iOS 27 SDK build. 5 macOS-only properties (`isLowPower`, `isHeadless`, `isRemovable`, `peerGroupID`, `maxTransferRate`) are referenced.
