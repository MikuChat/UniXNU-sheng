/* CN donor v0 header; staged framebuffer diagnostics, no flash writes. */
.text
.global _Head
.macro MARK count, delay
  ldr x13, =0xb8000000
  ldr x14, =\count
  mov x15, #-1
1:
  stp x15, x15, [x13], #16
  subs x14, x14, #16
  b.ne 1b
  dsb sy
  mrs x13, cntfrq_el0
  cbnz x13, 2f
  ldr x13, =19200000
2:
  mov x14, #\delay
  mul x13, x13, x14
  isb
  mrs x14, cntpct_el0
  add x13, x13, x14
3:
  isb
  mrs x14, cntpct_el0
  cmp x14, x13
  b.lo 3b
.endm
_Head:
  adr x1, _Payload
  b _Start
  .quad 0
  .quad 0x300000 + (_Payload - _Head)
  .quad 0xa
  .quad 0
  .quad 0
  .quad 0
  .ascii "ARM\x64"
  .long 0
_Start:
  MARK 0x40000, 5
  mov x4, x1
  ldr x5, =0xa7100000
  cmp x4, x5
  beq _Entry
  ldr x6, =0x300000
_CopyLoop:
  ldp x2, x3, [x4], #16
  stp x2, x3, [x5], #16
  subs x6, x6, #16
  b.ne _CopyLoop
  ldr x5, =0xa7100000
_Entry:
  dsb sy
  mrs x9, ctr_el0
  ubfx x9, x9, #16, #4
  mov x10, #4
  lsl x9, x10, x9
  sub x10, x9, #1
  bic x8, x5, x10
  ldr x7, =0x300000
  add x7, x5, x7
_CleanLoop:
  dc cvac, x8
  add x8, x8, x9
  cmp x8, x7
  b.lo _CleanLoop
  dsb sy
  ic iallu
  dsb sy
  isb
  MARK 0x180000, 5
  dsb sy
  isb
  br x5
_Dead:
  b _Dead
.ltorg
.balign 16
_Payload: