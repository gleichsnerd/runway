"""Structural gate for the exact extracted A0 or assembled RC7 source article."""
import ast
from hashlib import sha256
import io
from pathlib import Path
import sys
import tarfile
import unittest

OWNERS = {
    'alias': frozenset(('desktop/src/alias_lookup.js', 'rc6_alias_adapter.py', 'test_alias_lookup.py')),
    'receipt': frozenset(('desktop/src/pinned_workspace.js', 'dashboard/pinned_ideas.py', 'test_pinned_ideas.py')),
}
ASSEMBLY = ('desktop/src/entry.js', 'desktop/src/alias_lookup.js', 'desktop/src/pinned_workspace.js')


def split_boundary(root):
    missing = []
    for owner, names in OWNERS.items():
        missing.extend(f'{owner} source: {name}' for name in sorted(names) if not (root / name).is_file())
    if not (root / ASSEMBLY[0]).is_file():
        missing.append(f'entry source: {ASSEMBLY[0]}')
    tree = ast.parse((root / 'build_runtime.py').read_text())
    inputs = None
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'DESKTOP_SOURCES' for t in node.targets):
            inputs = ast.literal_eval(node.value)
    if inputs != ASSEMBLY:
        missing.append('desktop/plugin.js source mapping')
    if 'dashboard/pinned_ideas.py' not in (root / 'build_runtime.py').read_text():
        missing.append('dashboard/pinned_ideas.py runtime mapping')
    return missing


def inventory(root):
    result = {}
    for p in sorted(root.rglob('*')):
        if p.is_symlink() or not (p.is_file() or p.is_dir()):
            raise ValueError(f'Non-regular article member: {p.name}')
        if p.is_file():
            result[p.relative_to(root).as_posix()] = sha256(p.read_bytes()).hexdigest()
    return result


def pack(root):
    blob = io.BytesIO()
    with tarfile.open(fileobj=blob, mode='w', format=tarfile.USTAR_FORMAT) as archive:
        for name in inventory(root):
            data = (root / name).read_bytes()
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), 0o644
            archive.addfile(info, io.BytesIO(data))
    return blob.getvalue()


def unpack(blob, expected, target):
    """Verify the entire file-only article before creating the destination."""
    with tarfile.open(fileobj=io.BytesIO(blob), mode='r:') as archive:
        files = {}
        for member in archive:
            name = member.name
            path = Path(name)
            if (name not in expected or name in files or path.is_absolute() or not path.parts
                    or '..' in path.parts or path.as_posix() != name or member.type != tarfile.REGTYPE
                    or (member.mode, member.uid, member.gid, member.mtime) != (0o644, 0, 0, 0)):
                raise ValueError(f'Unexpected archive member: {name}')
            data = archive.extractfile(member).read()
            if sha256(data).hexdigest() != expected[name]:
                raise ValueError(f'Archive member hash mismatch: {name}')
            files[name] = data
    if files.keys() != expected.keys():
        raise ValueError('Missing archive member')
    target.mkdir(mode=0o700)
    for name, data in files.items():
        path = target / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('xb') as handle:
            handle.write(data)


class Artifact(unittest.TestCase):
    def test_disjoint_boundary(self):
        self.assertFalse(OWNERS['alias'] & OWNERS['receipt'])
        self.assertEqual(split_boundary(Path(__file__).resolve().parent), [])


if __name__ == '__main__':
    failures = split_boundary(Path(sys.argv[1]).resolve(strict=True))
    if failures:
        print('Structural RED: absent owned paths/maps:\n' + '\n'.join(failures))
        sys.exit(3)
    print('Structural GREEN: disjoint owned paths and build mappings')
