/* Loaded into the RX62N's on-chip RAM by QEMU's generic loader, which
   starts at the ELF entry. No initialised data: the program has none. */
ENTRY(_start)

MEMORY
{
  RAM (rwx) : ORIGIN = 0x00001000, LENGTH = 0x17000
}

SECTIONS
{
  .text : { KEEP(*(.text.start)) *(.text .text.*) } > RAM
  .rodata : { *(.rodata .rodata.*) } > RAM
  .bss (NOLOAD) : { *(.bss .bss.*) *(COMMON) } > RAM
  /DISCARD/ : { *(.data .data.*) *(.eh_frame*) }
  __stack_top = 0x00017ff0;
}
