#!/usr/bin/env python3
"""Prepare independently verified iPadOS 27 root policies and size-check the new installation."""
import hashlib
import json
import subprocess
import sys
import tomllib
from pathlib import Path

DEVICE = Path(__file__).resolve().parents[1]
ROOT = (DEVICE / tomllib.loads((DEVICE / 'board.toml').read_text())['package']['unixnu']).resolve()
sys.path.insert(0, str(ROOT / 'scripts'))
from unixnu.cli import parser, prepare
from unixnu.config import Context
from unixnu.ipsw import Ipsw
from unixnu.userdata import disk_blocks, image_size

def main():
    subprocess.run([sys.executable, str(DEVICE / 'scripts/extract-files.py'),
                    '--device', str(DEVICE)], check=True)
    subprocess.run([sys.executable, str(DEVICE / 'drivers/Ath12kWifi/tools/fetch-sources.py')], check=True)
    ctx = Context(parser().parse_args(['build', 'kernel', '-D', str(DEVICE), '--os', '27']))
    if ctx.work.parent.name != 'ipados-27.0.1-24A446':
        raise SystemExit('Unexpected OS profile')
    runtime = ctx.work / 'runtime'
    if (runtime / 'data.dbr').exists():
        raise SystemExit('Fresh iPadOS build refuses an existing Data seed')
    prepare(ctx, ['kernel'])
    source = Ipsw(ctx)
    runtime.mkdir(parents=True, exist_ok=True)
    policies = DEVICE / 'scripts/policies' / ctx.work.parent.name
    names = [w['name'] for w in ctx.board['userdata']['windows']]
    if names != ['OS', 'SystemOS']:
        raise SystemExit('Unexpected root window layout')
    geometry = ctx.board['userdata']
    capacity = (geometry['last_lba'] - geometry['first_lba'] + 1) * geometry.get('lba_bytes', 4096)
    reserve = (ctx.board['payload']['runtime']['data_gib'] + 1) * 2**30
    align = lambda n: (n + 2**20 - 1) // 2**20 * 2**20
    cursor = 2**20
    anchors = set()
    for window in ctx.board['userdata']['windows']:
        name = window['name']
        raw = runtime / f'{name}.raw'
        image = source.disk_image(window['component'])
        size = image_size(image)
        digest = hashlib.sha256()
        written = 0
        try:
            with raw.open('wb') as output:
                for block in disk_blocks(image, size):
                    output.write(block)
                    digest.update(block)
                    written += len(block)
            expected = ctx.board['root'][name.lower() + '_image_sha256']
            volume = ctx.board['root'][name.lower() + '_volume_uuid']
            if written != size or digest.hexdigest() != expected:
                raise SystemExit(f'{name}: IPSW root size or pinned SHA-256 mismatch')
            subprocess.run([sys.executable, str(ROOT / 'scripts/make-root-policies.py'),
                            '--tree', str(ctx.tree), '--output', str(policies),
                            '--window', f'{name}={raw}:{volume}'], check=True)
            check = json.loads((policies / name / 'verification.json').read_text())
            if (not check['real_c_signature_and_block_verification'] or
                    check['image_sha256'] != expected or check['volume_uuid'] != volume.upper()):
                raise SystemExit(f'{name}: policy verification failed')
            anchors.add(hashlib.sha256((policies / name / 'trusted-key.bin').read_bytes()).hexdigest())
            table = ctx.tree / 'build' / f'verified-root-{name}' / 'hashes.bin'
            cursor += align(size) + align(table.stat().st_size)
        finally:
            raw.unlink(missing_ok=True)
    if len(anchors) != 1 or cursor + reserve > capacity:
        raise SystemExit(f'Root policy anchor or Data geometry invalid: root={cursor}, reserve={reserve}, capacity={capacity}')
    print(f'PASS: iPadOS 27.0.1 root windows verified against official pins; root={cursor}; Data+reserve={reserve}; userdata={capacity}')

if __name__ == '__main__':
    main()
