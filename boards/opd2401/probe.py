#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Compare a compiled OPD2401 hardware tree to one explicitly named Android device."""
import argparse
import json
from pathlib import Path
import re
import runpy
import subprocess
import sys
import tempfile
import tomllib

BOARD = Path(__file__).resolve().parent
REPO = BOARD.parents[1]
sys.path.insert(0, str(REPO / 'boot/adt'))
from unixnu import devicetree as dt  # noqa: E402

CONFIG = tomllib.loads((BOARD / 'board.toml').read_text())
# Linux v6.18 arch/arm64/include/asm/cputype.h:54,84,93-94.
CORES = {0xd80: 'arm,cortex-a520', 0xd81: 'arm,cortex-a720', 0xd82: 'arm,cortex-x4'}
BOOT = ('ro.boot.dtb_idx', 'ro.boot.dtbo_idx', 'ro.boot.flash.locked',
        'ro.boot.vbmeta.device_state', 'ro.boot.verifiedbootstate')


def parse(text):
    facts, parts, paths = {}, {}, {}
    current = implementer = None
    for line in text.splitlines():
        if match := re.fullmatch(r'processor\s*:\s*(\d+)', line):
            if current is not None:
                raise ValueError('Missing CPU part')
            current = int(match[1])
        elif match := re.fullmatch(r'CPU implementer\s*:\s*(0x[0-9a-fA-F]+)', line):
            if current is None or implementer is not None or int(match[1], 16) != 0x41:
                raise ValueError('Expected one Arm implementer per CPU')
            implementer = match[1]
        elif match := re.fullmatch(r'CPU part\s*:\s*(0x[0-9a-fA-F]+)', line):
            part = int(match[1], 16)
            if implementer is None or current in parts or part not in CORES:
                raise ValueError('Missing, duplicate or unsupported CPU identity')
            parts[current] = CORES[part]
            current = implementer = None
        elif match := re.fullmatch(r'cpu(\d+)=.*/cpus/cpu@([0-9a-fA-F]+)', line):
            index = int(match[1])
            if index in paths:
                raise ValueError(f'Duplicate cpu{index} node')
            paths[index] = int(match[2], 16)
        else:
            key, sep, value = line.partition('=')
            if not sep or key in facts or (key not in CONFIG['android'] and key not in BOOT):
                raise ValueError('Unexpected Android probe response')
            facts[key] = value
    for key, expected in CONFIG['android'].items():
        if facts.get(key) != expected:
            raise ValueError(f'{key} does not match the OPD2401 reference')
    if current is not None or not parts or parts.keys() != paths.keys() or sorted(parts) != list(range(len(parts))):
        raise ValueError('Incomplete Android CPU list')
    facts['cpus'] = [(paths[i], parts[i]) for i in range(len(parts))]
    return facts


def observe(serial):
    command = '''
for key in %s; do echo "$key=$(getprop "$key")"; done
for key in soc_id revision; do echo "$key=$(cat "/sys/devices/soc0/$key")"; done
grep -E "^(processor|CPU implementer|CPU part)[[:space:]]*:" /proc/cpuinfo
for cpu in /sys/devices/system/cpu/cpu[0-9]*; do
    echo "${cpu##*/}=$(readlink "$cpu/of_node")"
done
''' % ' '.join([*(key for key in CONFIG['android'] if key.startswith('ro.')), *BOOT])
    output = subprocess.run(['adb', '-s', serial, 'shell', command], text=True, capture_output=True, check=True)
    return parse(output.stdout)


def compile_tree(work):
    build = runpy.run_path(str(REPO / 'tools/boot-build-kc.py'))
    path = build['board_dtb'](work, work / 'hardware.dtb', BOARD / 'opd2401.dts')
    return dt.read_fdt(path.read_bytes()), dt.generate(path, CONFIG)


def topology(root):
    cpus, = [node for node in root.children if node.name == 'cpus']
    result = []
    for cpu in cpus.children:
        if cpu.enabled():
            (address, _), = dt.registers(cpu)
            name, = cpu.strings('compatible')
            result.append((address, name))
    return result


def compare(root, facts):
    if topology(root) != facts['cpus']:
        raise ValueError('CPU node order, affinity or part differs from the board tree')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--serial', help='compare with this ADB target; omit for offline compilation')
    args = parser.parse_args()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            root, adt = compile_tree(Path(tmp))
        report = {'target': root.strings('model')[0], 'adt_bytes': len(adt), 'tree_cpus': topology(root),
                  'scope': 'host tree only; placeholder RAM; no boot or installation'}
        if args.serial is not None:
            if not args.serial.strip():
                parser.error('an explicit ADB serial is required')
            report['android'] = observe(args.serial)
            compare(root, report['android'])
        print(json.dumps(report, indent=2))
    except subprocess.CalledProcessError as exc:
        parser.exit(1, f'{exc.cmd[0]} failed (exit {exc.returncode})\n')
    except (ValueError, OSError, dt.Error) as exc:
        parser.exit(1, f'{exc}\n')


if __name__ == '__main__':
    main()
