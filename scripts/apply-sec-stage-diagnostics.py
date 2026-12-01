#!/usr/bin/env python3
"""Add temporary, visible SEC stage markers to a disposable sheng UEFI checkout."""
import argparse
import json
from pathlib import Path

EDITS = json.loads("{\"Silicon/Silicium/SiliciumPkg/Sec/AArch64/ModuleEntryPoint.S\":[[\".set CTRL_SPAN_BIT, BIT23\\n\",\".set CTRL_SPAN_BIT, BIT23\\n\\n.macro SEC_STAGE number\\n  mov x17, x0\\n  mov x0, #\\\\number\\n  bl .Lsec_stage_mark\\n  mov x0, x17\\n.endm\\n\"],[\"  msr   SPSel, #1\\n  isb\\n\",\"  msr   SPSel, #1\\n  isb\\n  SEC_STAGE 1\\n\"],[\"  mov   x0, x20\\n\",\"  mov   x0, x20\\n  SEC_STAGE 2\\n\"],[\"  bl    ASM_PFX (PlatformAssemblyInitialize)\\n\",\"  bl    ASM_PFX (PlatformAssemblyInitialize)\\n  SEC_STAGE 3\\n\"],[\"  b.lt  0b\\n\",\"  b.lt  0b\\n  SEC_STAGE 4\\n\"],[\"ASM_PFX (gSecEntryArg0):\\n  .quad 0\",\"ASM_PFX (gSecEntryArg0):\\n  .quad 0\\n\\n// Diagnostic only: 1..12 white strips, 64 KiB white + 64 KiB black each.\\n// Uses only the first 0x180000 bytes of the previously verified framebuffer.\\n// No stack, no memory outside the framebuffer, preserves x0 and x17.\\nASM_FUNC (SecStageMark)\\n.Lsec_stage_mark:\\n  movz  x9, #0xb800, lsl #16\\n  mov   x10, #12\\n  mov   x12, x0\\n  mov   x15, #-1\\n.Lstage_strip:\\n  cmp   x12, #0\\n  csel  x13, x15, xzr, hi\\n  mov   x11, #0x10000\\n.Lstage_white:\\n  stp   x13, x13, [x9], #16\\n  subs  x11, x11, #16\\n  b.ne  .Lstage_white\\n  mov   x11, #0x10000\\n.Lstage_gap:\\n  stp   xzr, xzr, [x9], #16\\n  subs  x11, x11, #16\\n  b.ne  .Lstage_gap\\n  subs  x12, x12, #1\\n  csel  x12, x12, xzr, hs\\n  subs  x10, x10, #1\\n  b.ne  .Lstage_strip\\n  dsb   sy\\n  mrs   x9, cntfrq_el0\\n  cbnz  x9, .Lstage_timer\\n  ldr   x9, =19200000\\n.Lstage_timer:\\n  lsl   x9, x9, #1\\n  isb\\n  mrs   x10, cntpct_el0\\n  add   x9, x9, x10\\n.Lstage_wait:\\n  isb\\n  mrs   x10, cntpct_el0\\n  cmp   x10, x9\\n  b.lo  .Lstage_wait\\n  ret\\n.ltorg\\n\"]],\"Silicon/Silicium/SiliciumPkg/Sec/Sec.c\":[[\"extern UINT64  gSecEntryArg0;\",\"extern UINT64  gSecEntryArg0;\\nextern VOID SecStageMark (UINTN Stage);\"],[\"SecEntry (VOID)\\n{\",\"SecEntry (VOID)\\n{\\n  SecStageMark (5);\"],[\"  ArmWriteVBar ((UINTN)SecVectorTable);\",\"  ArmWriteVBar ((UINTN)SecVectorTable);\\n  SecStageMark (6);\"]],\"Platforms/Xiaomi/shengPkg/Library/ShengPlatformSecLib/ShengPlatformSecLib.c\":[[\"extern UINT64 gSecEntryArg0;\",\"extern UINT64 gSecEntryArg0;\\nextern VOID SecStageMark (UINTN Stage);\"],[\"PlatformInitialize (VOID)\\n{\",\"PlatformInitialize (VOID)\\n{\\n  SecStageMark (7);\"],[\"  INT64 Status = ShengWatchdogCall (BR_WDT_STATUS, 0, 0);\",\"  SecStageMark (8);\\n  INT64 Status = ShengWatchdogCall (BR_WDT_STATUS, 0, 0);\"],[\"  DEBUG ((DEBUG_ERROR, \\\"Sheng guard: mark=%d %02x->%02x status=%Ld set=%Ld enable=%Ld\\\\n\\\",\\n          Mark, Before, After, Status, Set, Enable));\",\"  SecStageMark (9);\\n  // Diagnostic A/B test: omit the early framebuffer DEBUG call only.\\n  // Preserve all guard result checks and reset behavior.\"],[\"    ShengWatchdogCall (0x84000009, 0, 0);\",\"    SecStageMark (10);\\n    ShengWatchdogCall (0x84000009, 0, 0);\"],[\"  ShengPrepareMemoryMap ((CONST VOID *)(UINTN)gSecEntryArg0);\",\"  SecStageMark (11);\\n  ShengPrepareMemoryMap ((CONST VOID *)(UINTN)gSecEntryArg0);\\n  SecStageMark (12);\"]]}")

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--uefi", required=True, type=Path)
    p.add_argument("--check", action="store_true")
    args = p.parse_args()
    staged = {}
    for name, changes in EDITS.items():
        path = args.uefi / name
        text = path.read_text(encoding="utf-8")
        for old, new in changes:
            assert text.count(old) == 1, f"{name}: expected exactly one anchor {old!r}"
            assert new not in text, f"{name}: already instrumented"
            text = text.replace(old, new, 1)
        staged[path] = text
        print(f"verified {len(changes)} anchors: {name}")
    if not args.check:
        for path, text in staged.items():
            path.write_text(text, encoding="utf-8", newline="\n")
    print("SEC stage patch " + ("check passed" if args.check else "applied"))

if __name__ == "__main__":
    main()
