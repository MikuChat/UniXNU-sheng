#!/usr/bin/env python3
"""Apply the sheng RAM changes to disposable build checkouts."""

import argparse
from pathlib import Path

MEMORY_MAP = Path('Platforms/Xiaomi/shengPkg/Library/MemoryMapLib')
SILICIUM_DSC = Path('Silicon/Silicium/SiliciumPkg/SiliciumPkg.dsc.inc')
BOOT_MEM_DXE = Path('Platforms/Xiaomi/shengPkg/Drivers/ShengBootMemoryDxe/ShengBootMemoryDxe.c')
SEC = Path('Platforms/Xiaomi/shengPkg/Library/ShengPlatformSecLib/ShengPlatformSecLib.c')
DARWIN_BOOT = Path('drivers/DarwinBoot/DarwinBootPkg/Driver')
XNU_PATCH = Path('patches/xnu-12377/native-4k-bootstrap-capacity.patch')


def edit(files, path, before, after):
    text = files[path] if path in files else path.read_text()
    if text.count(after) == 1:
        assert text.count(before) == after.count(before), f'{path}: ambiguous patched anchor {before!r}'
        return
    assert text.count(before) == 1, f'{path}: expected one match for {before!r}'
    files[path] = text.replace(before, after, 1)


def patch_uefi(files, root):
    dsc = root / SILICIUM_DSC
    if dsc.is_file():
        edit(
            files,
            dsc,
            '[BuildOptions.common.EDKII.MM_CORE_STANDALONE,BuildOptions.common.EDKII.MM_STANDALONE]\n'
            '  *_CLANGPDB_AARCH64_CC_FLAGS = -mstrict-align',
            '[BuildOptions.common.EDKII.SEC,BuildOptions.common.EDKII.MM_CORE_STANDALONE,BuildOptions.common.EDKII.MM_STANDALONE]\n'
            '  *_CLANGPDB_AARCH64_CC_FLAGS = -mstrict-align',
        )

    boot_mem = root / BOOT_MEM_DXE
    if boot_mem.is_file():
        edit(files, boot_mem, '#define MAX_RANGES        64', '#define MAX_RANGES        128')

    edit(files, root / SEC,
         '  DEBUG ((DEBUG_ERROR, "Sheng guard: mark=%d %02x->%02x status=%Ld set=%Ld enable=%Ld\\n",\n'
         '          Mark, Before, After, Status, Set, Enable));',
         '  // SEC must not enter the framebuffer serial path before the memory map is prepared.')

    path = root / MEMORY_MAP / 'MemoryMapLib.c'
    if 'ShengCoalesce24GiBBanks' not in path.read_text():
        raise ValueError(f'{path}: apply patches/sheng-cn-memory-base.patch first')


def patch_payload(files, root):
    path = root / 'scripts/unixnu/devicetree.py'
    edit(files, path, "        chosen.append(('darwinboot-memory-excluded', bytes(16 * slots)))", '''
        chosen.append(('darwinboot-memory-excluded', bytes(16 * slots)))
    if 'owned_memory_max_size' in options:
        if not options.get('owned_memory_size') or not options.get('owned_memory_excluded_ranges'):
            raise Error('Owned memory maximum requires a base size and excluded ranges')
        maximum = int(str(options['owned_memory_max_size']), 0)
        if not size <= maximum <= 0x280000000 or maximum % 0x200000:
            raise Error('Owned memory maximum must be between the base size and 10 GiB in 2 MiB steps')
        chosen.append(('darwinboot-memory-max-size', struct.pack('<Q', maximum)))'''.lstrip('\n'))
    path = root / 'scripts/unixnu/payload.py'
    edit(files, path, "    else:\n        command = ['python3', ctx.tree / adt['tool'], '--output', payloads / 'kernel.macho.adt',",
         "    else:\n        if 'owned_memory_max_size' in adt:\n"
         "            raise Error('Owned memory maximum requires a schema-2 device tree')\n"
         "        command = ['python3', ctx.tree / adt['tool'], '--output', payloads / 'kernel.macho.adt',")


def patch_darwinboot(files, root):
    driver = root / DARWIN_BOOT
    edit(files, driver / 'WindowSize.h',
         '  return size >= 0x10000000ULL && size <= 0x400000000ULL && !(size & 0x1fffffULL);\n}\n#endif',
         '''  return size >= 0x10000000ULL && size <= 0x400000000ULL && !(size & 0x1fffffULL);
}

static inline int DarwinWindowMaxValid(unsigned long long base, unsigned long long maximum, int excluded) {
  return excluded && DarwinWindowSizeValid(base) && maximum >= base &&
    maximum <= 0x280000000ULL && !(maximum & 0x1fffffULL);
}
#endif''')
    path = driver / 'DarwinBoot.c'
    edit(files, path, 'UINT64 *WindowSize, BOOLEAN *KeepPacked', 'UINT64 *WindowSize, UINT64 *MaxWindowSize, BOOLEAN *KeepPacked')
    edit(files, path, '  UINTN  MemoryCandidate;', '  UINTN  MemoryCandidate;\n  UINTN  MaxMemoryCandidate;')
    edit(files, path, '  MemoryCandidate = MAX_UINTN;', '  MemoryCandidate = MAX_UINTN;\n  MaxMemoryCandidate = MAX_UINTN;')
    edit(files, path, '    // The table the loader fills with the ranges of the window', '''    if (AsciiStrCmp ((CONST CHAR8 *)(Data + *Offset - 36), "darwinboot-memory-max-size") == 0) {
      if ((MaxMemoryCandidate != MAX_UINTN) || (Length != 8)) { return FALSE; }
      MaxMemoryCandidate = *Offset;
    }
    // The table the loader fills with the ranges of the window''')
    edit(files, path, '  if (InputsCandidate != MAX_UINTN) {', '''  if (MaxMemoryCandidate != MAX_UINTN) {
    if ((Path != 1) || (*MaxWindowSize != 0) ||
        !DarwinWindowMaxValid (MemoryCandidate == MAX_UINTN ? 0 : *WindowSize,
                               U64 (Data + MaxMemoryCandidate), ExcludedCandidate != MAX_UINTN)) { return FALSE; }
    *MaxWindowSize = U64 (Data + MaxMemoryCandidate);
  }
  if (InputsCandidate != MAX_UINTN) {''')
    edit(files, path, 'PolicyOffset, WindowSize, KeepPacked,', 'PolicyOffset, WindowSize, MaxWindowSize, KeepPacked,')
    edit(files, path, '&PolicyOffset, &WindowSize, &KeepPacked,', '&PolicyOffset, &WindowSize, &MaxWindowSize, &KeepPacked,')
    edit(files, path, '  UINT64                          WindowSize;',
         '  UINT64                          WindowSize;\n  UINT64                          MaxWindowSize;')
    edit(files, path, '  WindowSize = 0;', '  WindowSize = 0;\n  MaxWindowSize = 0;')
    edit(files, path, '  if (Kernel.Base > MAX_UINT64 - WindowSize) { Status = EFI_LOAD_ERROR; goto Fail; }', '''
  if (Kernel.Base > MAX_UINT64 - WindowSize ||
      (MaxWindowSize != 0 && Kernel.Base > MAX_UINT64 - MaxWindowSize)) { Status = EFI_LOAD_ERROR; goto Fail; }'''.lstrip('\n'))
    window = driver / 'MemoryWindow.h'
    edit(files, window, '  return Span;\n}\n#endif', '''  return Span;
}

// The opt-in sheng window must start in the first high bank and actually cover
// conventional tail DRAM. Compare against the best legacy window, accounting
// for excluded-table coalescing and the extra bootstrap reserve.
STATIC
UINT64
DarwinShengExpandedStart (
  CONST VOID *Map, UINTN MapSize, UINTN Stride, UINT64 Block, UINT64 Offset,
  UINT64 BaseHead, UINT64 BaseSize, UINT64 Head, UINT64 Size,
  UINT8 *ExcludedTable, UINTN ExcludedCapacity, UINT64 SkipUsable, UINT64 SkipAddress,
  UINT64 *Usable
  )
{
  UINT64 Baseline;
  UINT64 Legacy = DarwinWindowStart (Map, MapSize, Stride, Block, Offset, BaseHead, BaseSize,
                                     MAX_UINT64, 0, &Baseline);
  if (Legacy < 0x880000000ULL || Size <= BaseSize) { return 0; }
  for (;;) {
    UINT64 Candidate = DarwinWindowStart (Map, MapSize, Stride, Block, Offset, Head, Size,
                                          SkipUsable, SkipAddress, Usable);
    if (Candidate == 0 || *Usable <= Baseline + (Head - BaseHead)) { return 0; }
    SkipUsable = *Usable;
    SkipAddress = Candidate;
    if (Candidate < 0x880000000ULL || Candidate >= 0x8c0000000ULL ||
        Candidate + Size <= 0xa00000000ULL) { continue; }
    BOOLEAN Tail = FALSE;
    for (UINTN Index = 0; Index + Stride <= MapSize; Index += Stride) {
      UINT64 Start, End;
      if (DarwinDescriptorRange ((CONST EFI_MEMORY_DESCRIPTOR *)((CONST UINT8 *)Map + Index),
                                 TRUE, &Start, &End) &&
          End > 0xa00000000ULL && Start < Candidate + Size) {
        Tail = TRUE;
        break;
      }
    }
    if (!Tail) { continue; }
    UINT64 Excluded;
    DarwinWindowExclusions (Map, MapSize, Stride, Candidate, Size, ExcludedTable, ExcludedCapacity, &Excluded);
    if (Size - Excluded > Baseline + (Head - BaseHead)) { return Candidate; }
  }
}

// High fragments can consume outside slots or stretch XNU's 4 GiB adoption
// envelope beyond its limit. For this sheng layout publish its low bank alone.
STATIC
UINTN
DarwinShengOutsideRanges (
  CONST VOID *Map, UINTN MapSize, UINTN Stride, UINT64 Base, UINT64 Size, BOOLEAN Adaptive,
  UINT64 Alignment, UINT64 Minimum, BOOLEAN IncludeBootServices,
  CONST DARWIN_PHYS_RANGE *Exclude, UINTN ExcludeCount,
  UINT8 *Table, UINTN Capacity, UINT64 *Bytes
  )
{
  if (Adaptive && Base >= 0x880000000ULL) {
    Base = 0x100000000ULL;
    Size = MAX_UINT64 - Base;
  }
  return DarwinOutsideRangesEx (Map, MapSize, Stride, Base, Size, Alignment, Minimum,
                                IncludeBootServices, Exclude, ExcludeCount, Table, Capacity, Bytes);
}

#endif''')
    edit(files, path,
         'AllocateSpan (KERNEL *Kernel, UINT64 WindowSize, UINT64 HeadSize, EFI_PHYSICAL_ADDRESS *Address)',
         '''AllocateSpan (KERNEL *Kernel, UINT64 WindowSize, UINT64 HeadSize, UINT64 BaseSize, UINT64 BaseHead,
              UINT8 *ExcludedTable, UINTN ExcludedCapacity, EFI_PHYSICAL_ADDRESS *Address)''')
    edit(files, path, '''    Candidate = DarwinWindowStart (Map, Size, Stride, BLOCK_SIZE, Kernel->Base & (BLOCK_SIZE - 1), HeadSize, WindowSize,
                                   SkipUsable, SkipAddress, &Usable);''', '''    if (BaseSize != 0) {
      Candidate = DarwinShengExpandedStart (Map, Size, Stride, BLOCK_SIZE, Kernel->Base & (BLOCK_SIZE - 1),
                                             BaseHead, BaseSize, HeadSize, WindowSize, ExcludedTable, ExcludedCapacity,
                                             SkipUsable, SkipAddress, &Usable);
    } else {
      Candidate = DarwinWindowStart (Map, Size, Stride, BLOCK_SIZE, Kernel->Base & (BLOCK_SIZE - 1), HeadSize, WindowSize,
                                     SkipUsable, SkipAddress, &Usable);
    }''')
    edit(files, path, '  if (EFI_ERROR (Status)) {\n    UnicodeSPrint (Line, sizeof (Line), L"NO WINDOW %lx HEAD %lx",',
         '  if (EFI_ERROR (Status) && BaseSize == 0) {\n'
         '    UnicodeSPrint (Line, sizeof (Line), L"NO WINDOW %lx HEAD %lx",')
    edit(files, path, '    if (!DarwinBootArgDisabled (CommandLine, "window-auto=0")) {',
         '    if (MaxWindowSize == 0 && !DarwinBootArgDisabled (CommandLine, "window-auto=0")) {')
    edit(files, path, '\n    Status = AllocateSpan (&Kernel, WindowSize, HeadSize, &Address);', '''
    Status = EFI_OUT_OF_RESOURCES;
    if (MaxWindowSize > WindowSize) {
      UINT64 MaxHead = ALIGN_VALUE (Layout.Used + DARWIN_WINDOW_RESERVE (MaxWindowSize), EFI_PAGE_SIZE);
      Status = AllocateSpan (&Kernel, MaxWindowSize, MaxHead, WindowSize, HeadSize,
                             (UINT8 *)Tree + ExcludedOffset, ExcludedCapacity, &Address);
      if (!EFI_ERROR (Status)) {
        WindowSize = MaxWindowSize;
        HeadSize = MaxHead;
      }
    }
    if (EFI_ERROR (Status)) {
      Status = AllocateSpan (&Kernel, WindowSize, HeadSize, 0, 0, NULL, 0, &Address);
    }''')
    edit(files, path, '\n      WindowSize = ConfigWindowSize;\n      HeadSize = ALIGN_VALUE (Layout.Used + DARWIN_WINDOW_RESERVE (WindowSize), EFI_PAGE_SIZE);\n      Status = AllocateSpan (&Kernel, WindowSize, HeadSize, &Address);',
         '\n      WindowSize = ConfigWindowSize;\n      HeadSize = ALIGN_VALUE (Layout.Used + DARWIN_WINDOW_RESERVE (WindowSize), EFI_PAGE_SIZE);\n      Status = AllocateSpan (&Kernel, WindowSize, HeadSize, 0, 0, NULL, 0, &Address);')
    for prefix in ('      ', '        '):
        edit(files, path, f'\n{prefix}OutsideCount = DarwinOutsideRangesEx (\n{prefix}                 Map, MapSize, Stride, Address, WindowSize,',
             f'\n{prefix}OutsideCount = DarwinShengOutsideRanges (\n{prefix}                 Map, MapSize, Stride, Address, WindowSize, MaxWindowSize != 0,')


def patch_xnu(files, root):
    path = root / XNU_PATCH
    marker = 'diff --git a/osfmk/arm/pmap/pmap.h b/osfmk/arm/pmap/pmap.h\n'
    edit(files, path, marker + 'index f9e841f8..0c6ba7c9 100644\n--- a/osfmk/arm/pmap/pmap.h',
         marker + '--- a/osfmk/arm/pmap/pmap.h')
    edit(files, path, '+/* Native 4 KiB: two roots plus up to seven L2 pages per 6 GiB mapping.',
         '+/* Native 4 KiB: two roots plus up to eleven L2 pages per 10 GiB mapping.')
    edit(files, path, '+#define BOOTSTRAP_TABLE_SIZE (ARM_PGBYTES * 16)',
         '+#define BOOTSTRAP_TABLE_SIZE (ARM_PGBYTES * 24)')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('uefi', 'unixnu'):
        parser.add_argument(f'--{name}', type=Path, help=f'path to the {name} build checkout')
    args = parser.parse_args()
    if not any((args.uefi, args.unixnu)):
        parser.error('provide --uefi, --unixnu')
    if not __debug__:
        parser.error('run with Python assertions enabled')

    files = {}
    if args.uefi:
        patch_uefi(files, args.uefi)
    if args.unixnu:
        patch_payload(files, args.unixnu)
        patch_darwinboot(files, args.unixnu)
        patch_xnu(files, args.unixnu)
    for path, text in files.items():
        path.write_text(text)
        print(f'Patched {path}')
    if not files:
        print('sheng RAM patches already applied')


if __name__ == '__main__':
    main()
