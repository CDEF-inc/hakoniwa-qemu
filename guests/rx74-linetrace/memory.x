/* RX74M (EK-RX74M, and QEMU's ek-rx74m): booted from the 1 MB code MRAM
   ending at 0xFFFFFFFF. RAM is the on-chip RAM at its secure addresses,
   which is how a reset leaves it. */
MEMORY
{
  RAM (rwx) : ORIGIN = 0x82000000, LENGTH = 0x170000
  ROM (rx)  : ORIGIN = 0xFFF00000, LENGTH = 1M
}
