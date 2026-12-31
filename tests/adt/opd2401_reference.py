# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Offline integration test against OPPO's Android 16 Pad 3 Pro device tree.

Use clean checkouts of the two oppo-source repositories below, both at
oppo/sm8650_b_16.0.0_pad_3_pro. Needs clang, dtc and fdtoverlay.
Run from the project root with:
    python3 -m tests.adt.opd2401_reference MODULES_CHECKOUT KERNEL_CHECKOUT

Compares the serialized Apple-side data to a vendor tree built from source.
The vendor base has an empty RAM map. Neither tree is a boot image.
"""
import argparse
from pathlib import Path
import runpy
import struct
import subprocess
import tempfile
import unittest

from tests.adt.test_cpu_topology import REPO, dt, parse_adt

# oppo-source/android_kernel_modules_and_devicetree_oppo_sm8650
MODULES = '99e3447041a14fdbf7573aeeeefb431838298e31'
# oppo-source/android_kernel_oppo_sm8650 (dt-bindings)
KERNEL = 'db970dc17f54f9238bbe54cb55e7b8bc6aa0847e'


def vendor(work, modules, kernel):
    for repo, revision in ((modules, MODULES), (kernel, KERNEL)):
        head = subprocess.check_output(['git', '-C', repo, 'rev-parse', 'HEAD'], text=True).strip()
        if head != revision:
            raise ValueError(f'{repo.name} needs {revision}')
        subprocess.run(['git', '-C', repo, 'diff', '--quiet', 'HEAD', '--'], check=True)
    platform = modules / 'kernel_platform/qcom/proprietary/devicetree'
    subsystems = modules / 'vendor/qcom/proprietary'
    blobs = []
    for source in (platform / 'qcom/pineapplep-v2.dts',
                   platform / 'oplus/caihong-23926-pineapple-overlay.dts',
                   subsystems / 'display-devicetree/oplus/caihong-23926-display-pineapple-overlay.dts',
                   subsystems / 'wlan-devicetree/oplus/caihong-23926-wlan-pineapple-overlay.dts'):
        text = subprocess.check_output(['clang', '-E', '-nostdinc', '-undef', '-D__DTS__', '-x', 'assembler-with-cpp',
                                        '-I', kernel / 'include', '-I', platform, '-I', platform / 'qcom', source])
        blob = work / (source.stem + '.dtb')
        subprocess.run(['dtc', '-@', '-I', 'dts', '-O', 'dtb', '-o', blob, '-'], input=text, check=True)
        blobs.append(blob)
    merged = work / 'merged.dtb'
    subprocess.run(['fdtoverlay', '-i', blobs[0], '-o', merged, *blobs[1:]], check=True)
    return dt.read_fdt(merged.read_bytes()), dt.read_fdt(blobs[1].read_bytes())


def child(root, name):
    result, = [n for n in root.children if n.name == name]
    return result


def verify(stock, overlay, adt, android):
    check = unittest.TestCase()
    major, minor = map(int, android['revision'].split('.'))
    check.assertEqual(stock.cells('qcom,msm-id'), [int(android['soc_id']), major << 16 | minor])
    check.assertIn(int(android['ro.boot.prjname']), overlay.cells('oplus,project-id'))
    check.assertEqual(dt.registers(child(stock, 'memory')), [(0, 0)])
    _, tree, end = parse_adt(adt)
    check.assertEqual(end, len(adt))
    soc = child(stock, 'soc')
    cores = [n for n in child(stock, 'cpus').children if n.strings('device_type') == ['cpu']]
    cpus = tree['cpus'][1]
    check.assertEqual(len(cpus), len(cores))
    for i, node in enumerate(cores):
        cpu = cpus[f'cpu{i}'][0]
        check.assertEqual(dt.registers(node), [(int.from_bytes(cpu['reg'], 'little'), 0)])
        check.assertEqual(node.strings('enable-method'), ['psci'])
        check.assertEqual(int.from_bytes(cpu['timebase-frequency'], 'little'), child(soc, 'timer').scalar('clock-frequency'))
    for key in ('method', 'compatible'):
        check.assertEqual(tree['psci'][0][key], child(soc, 'psci').properties[key])
    vendor_gic, = [n for n in soc.children if 'arm,gic-v3' in n.strings('compatible')]
    bus, nodes = tree['arm-io']
    intc = nodes['intc'][0]
    start, base, span = struct.unpack('<QQQ', bus['ranges'])
    regions = [(off - start + base, size) for off, size in struct.iter_unpack('<QQ', intc['reg'])]
    check.assertEqual(regions, dt.registers(vendor_gic))
    for addr, size in regions:
        check.assertGreaterEqual(addr, base)
        check.assertLessEqual(addr + size, base + span)
    check.assertEqual(intc['compatible'], vendor_gic.properties['compatible'])
    check.assertEqual(int.from_bytes(intc['#interrupt-cells'], 'little'), vendor_gic.scalar('#interrupt-cells'))
    check.assertEqual(int.from_bytes(intc['redistributor-stride'], 'little'), dt.number(vendor_gic.cells('redistributor-stride')))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('modules', type=Path)
    parser.add_argument('kernel', type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        board = runpy.run_path(str(REPO / 'boards/opd2401/probe.py'))
        stock, overlay = vendor(Path(tmp), args.modules, args.kernel)
        _, adt = board['compile_tree'](Path(tmp))
        verify(stock, overlay, adt, board['CONFIG']['android'])
        print('PASS: SoC, project, CPU affinities, timebase, PSCI and GIC match OPPO source')
