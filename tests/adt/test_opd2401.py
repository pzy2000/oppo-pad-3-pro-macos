# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Decode the actual OPD2401 ADT and compare the hardware tree with Android's view."""
import json
import os
from pathlib import Path
import runpy
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from tests.adt.test_cpu_topology import REPO, dt, parse_adt

BOARD = REPO / 'boards/opd2401'
PARTS = ['d80'] * 2 + ['d81'] * 5 + ['d82']
FACTS = """ro.product.model=OPD2401
ro.product.device=OP5D76L1
ro.boot.prjname=23926
ro.soc.model=SM8650
ro.board.platform=pineapple
ro.boot.dtb_idx=4
ro.boot.dtbo_idx=3
ro.boot.flash.locked=1
ro.boot.vbmeta.device_state=locked
ro.boot.verifiedbootstate=green
soc_id=577
revision=2.0
""" + ''.join(f'processor : {i}\nCPU implementer : 0x41\nCPU part : 0x{part}\n' for i, part in enumerate(PARTS)) + ''.join(
    f'cpu{i}=/sys/firmware/devicetree/base/cpus/cpu@{i << 8:x}\n' for i in range(8))


class Opd2401(unittest.TestCase):
    def test_incomplete_board_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = subprocess.run([sys.executable, REPO / 'tools/build', '--board-dir', BOARD, 'boot',
                                  '--inputs', tmp, '--output', Path(tmp) / 'out'], text=True, capture_output=True)
            self.assertNotEqual(run.returncode, 0)
            self.assertIn('no modules.toml', run.stderr)
            self.assertFalse((Path(tmp) / 'out').exists())

    def test_android(self):
        probe = runpy.run_path(str(BOARD / 'probe.py'))
        with patch('subprocess.run', return_value=subprocess.CompletedProcess([], 0, FACTS)) as run:
            sample = probe['observe']('test-usb')
        self.assertEqual(run.call_args.args[0][:4], ['adb', '-s', 'test-usb', 'shell'])
        self.assertNotIn('test-usb', json.dumps(sample))
        self.assertEqual(sample['ro.boot.flash.locked'], '1')
        self.assertEqual(sample['ro.boot.dtbo_idx'], '3')
        for old, new in [('OPD2401', 'OPD2404'), ('OP5D76L1', 'OP5D77L1'), ('23926', '23927'),
                         ('SM8650', 'SM8750'), ('577', '557'), ('2.0', '1.0'),
                         ('0x41', '0x51'), ('processor : 5', 'processor : 4'), ('CPU part : 0xd82', ''),
                         ('cpu@700', 'cpu@zz'), ('cpu7=', 'cpu0=')]:
            with self.subTest(old=old), self.assertRaises(ValueError):
                probe['parse'](FACTS.replace(old, new))

    @unittest.skipUnless(shutil.which('dtc'), 'install the device tree compiler to check the compiled trees')
    def test_serialized_handoff(self):
        with patch.dict(os.environ, BOARD_DIR=str(BOARD)), tempfile.TemporaryDirectory() as tmp:
            probe = runpy.run_path(str(BOARD / 'probe.py'))
            root, adt = probe['compile_tree'](Path(tmp))
            sample = probe['parse'](FACTS)
            probe['compare'](root, sample)
            for old, new in [('cpu@600', 'cpu@10000'), ('0xd82', '0xd81')]:
                with self.subTest(old=old), self.assertRaises(ValueError):
                    probe['compare'](root, probe['parse'](FACTS.replace(old, new)))
            self.assertNotIn('reserved-memory', [child.name for child in root.children])
            _, children, end = parse_adt(adt)
            self.assertEqual(end, len(adt))
            self.assertEqual(children['product'][0]['product-name'], b'OPPO Pad 3 Pro\0')
            self.assertEqual(children['psci'][0]['method'], b'smc\0')
            cpus = children['cpus'][1]
            self.assertEqual(len(cpus), 8)
            for i, kind in enumerate(['a520'] * 2 + ['a720'] * 5 + ['x4']):
                cpu = cpus[f'cpu{i}'][0]
                self.assertEqual(cpu['state'], b'waiting\0' if i else b'running\0')
                self.assertEqual(cpu['compatible'], f'arm,cortex-{kind}\0'.encode())
                self.assertEqual(struct.unpack('<I', cpu['reg'])[0], i << 8)
                self.assertEqual(struct.unpack('<I', cpu['timebase-frequency'])[0], 19200000)
            bus, devices = children['arm-io']
            self.assertEqual(set(devices), {'intc'})
            child, base, length = struct.unpack('<QQQ', bus['ranges'])
            gic = devices['intc'][0]
            self.assertEqual(gic['compatible'], b'arm,gic-v3\0')
            self.assertEqual(struct.unpack('<I', gic['#interrupt-cells'])[0], 3)
            self.assertEqual(struct.unpack('<Q', gic['redistributor-stride'])[0], 0x40000)
            regions = list(struct.iter_unpack('<QQ', gic['reg']))
            self.assertEqual([(base + off - child, size) for off, size in regions],
                             [(0x17100000, 0x10000), (0x17180000, 0x200000)])
            for off, size in regions:
                self.assertGreaterEqual(off, child)
                self.assertLessEqual(off + size, child + length)

    @unittest.skipUnless(shutil.which('dtc'), 'requires dtc')
    def test_erhai_cannot_match(self):
        probe = runpy.run_path(str(BOARD / 'probe.py'))
        kc = runpy.run_path(str(REPO / 'tools/boot-build-kc.py'))
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            hardware = kc['board_dtb'](work, work / 'stock.dtb', REPO / 'boards/erhai/erhai.dts')
            with self.assertRaises(ValueError):
                probe['compare'](dt.read_fdt(hardware.read_bytes()), probe['parse'](FACTS))
