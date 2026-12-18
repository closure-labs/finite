"""Recover the non-versioned Linux export map used by intel_cvs."""
import hashlib
import struct
import sys


def export(name, provider, gpl, namespace):
    kind = 'EXPORT_SYMBOL_GPL' if gpl else 'EXPORT_SYMBOL'
    print('0x00000000', name, provider, kind, namespace, sep='\t')


def verify_btf(image, expected):
    section = image.get_section_by_name('.BTF')
    if not section or not section['sh_size'] or hashlib.sha256(section.data()).hexdigest() != expected:
        raise ValueError('Kernel BTF differs from the reviewed webcam ABI')


def kernel_exports(image):
    # Linux 7.3 kernel/module/internal.h, CONFIG_HAVE_ARCH_PREL32_RELOCATIONS.
    table = image.get_section_by_name('__ksymtab')
    strings = image.get_section_by_name('__ksymtab_strings')
    flags = image.get_section_by_name('__kflagstab').data()
    data = strings.data()

    def string(offset):
        if not 0 <= offset < len(data):
            raise ValueError('Invalid kernel export string offset')
        return data[offset:data.index(b'\0', offset)].decode('ascii')

    entries = struct.iter_unpack('<iii', table.data())
    for index, ((_, name, namespace), flag) in enumerate(zip(entries, flags, strict=True)):
        origin = table['sh_addr'] + index * 12 - strings['sh_addr']
        export(string(origin + 4 + name), 'vmlinux', flag & 1, string(origin + 8 + namespace))


def bridge_exports(image):
    # These are the only two external IPU_BRIDGE imports. The pinned
    # drivers/media/pci/intel/ipu-bridge.c exports both in this namespace.
    symbols = image.get_section_by_name('.symtab')
    for name in ('ipu_bridge_init', 'ipu_bridge_parse_ssdb'):
        if not symbols.get_symbol_by_name('__ksymtab_' + name):
            raise ValueError(f'Missing IPU bridge export {name}')
        export(name, 'ipu_bridge', True, 'INTEL_IPU_BRIDGE')


if __name__ == '__main__':
    from elftools.elf.elffile import ELFFile

    with open(sys.argv[1], 'rb') as kernel, open(sys.argv[2], 'rb') as bridge:
        image = ELFFile(kernel)
        verify_btf(image, sys.argv[3])
        kernel_exports(image)
        bridge_exports(ELFFile(bridge))
