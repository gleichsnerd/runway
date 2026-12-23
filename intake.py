"""Project-local Runway inbox. A receipt records a decision; it never permits work."""
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import unicodedata


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(',', ':')).encode('ascii')


def digest(obj):
    return hashlib.sha256(canonical(obj)).hexdigest()


def require(ok):
    if not ok:
        raise ValueError


def unique(pairs):
    require(len(dict(pairs)) == len(pairs))
    return dict(pairs)


def decode(raw):
    require(len(raw) <= 16384)
    obj = json.loads(raw.decode('utf-8'), object_pairs_hook=unique)
    require(isinstance(obj, dict))
    return obj


def ref(value):
    return isinstance(value, str) and re.fullmatch('[a-z0-9_-]{1,64}', value)


def refused(text):
    """First code point the shared character rule refuses, or None. Shared with the
    Desktop page and rc5. Rejects categories that never change between Unicode
    versions plus noncharacters; accepts code points this Python lists as
    unassigned, because a newer browser may already know them."""
    for char in text:
        point, kind = ord(char), unicodedata.category(char)
        if (kind in ('Cc', 'Cf', 'Cs', 'Co', 'Zl', 'Zp') or (kind == 'Zs' and char != ' ')
                or 0xFDD0 <= point <= 0xFDEF or point & 0xFFFE == 0xFFFE):
            return point
    return None


def acceptable(text):
    return refused(text) is None


def identity(record, project, board):
    require(set(record) == set('project board source item opened need acceptance'.split()))
    require(record['project'] == project and record['board'] == board)
    require(all(ref(record[f]) for f in ('project', 'board', 'source', 'item')))
    require(type(record['opened']) is int and 0 <= record['opened'] < 2**63)
    # An empty acceptance means the idea still needs refinement before any delivery.
    for name in ('need', 'acceptance'):
        text = record[name]
        require(isinstance(text, str) and acceptable(text) and len(text) <= 256)
        require(text.strip() or (name == 'acceptance' and text == ''))
    return digest([project, board, record['source'], record['item'], 'proposal'])


def read(path):
    require(not path.is_symlink() and path.is_file())
    with path.open('rb') as handle:
        doc = decode(handle.read(16385))
    checksum = doc.pop('checksum')
    require(checksum == digest(doc))
    return doc


def put(path, record):
    # Link a fully flushed file without overwriting a concurrent submission.
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        try:
            tmp.write(canonical(dict(record, checksum=digest(record))) + b'\n')
            tmp.flush()
            os.fsync(tmp.fileno())
            try:
                os.link(tmp.name, path)
            except FileExistsError:
                require(read(path) == record)
            fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            os.unlink(tmp.name)
    require(read(path) == record)


def disposition(row):
    require(set(row) == {'key', 'disposition', 'evidence'})
    require(re.fullmatch('[a-f0-9]{64}', row['key']) and ref(row['evidence']))
    require(row['disposition'] in ('filed', 'duplicate', 'declined', 'withdrawn'))
    return row['key']


def execute(root, project, board, action, *, submission=None):
    require(ref(project) and ref(board))
    items, receipts = root / 'items', root / 'receipts'
    if action == 'submit':
        row = decode(sys.stdin.buffer.read(16385)) if submission is None else submission
        key = identity(row, project, board)
    for folder in (root, items, receipts):
        if action == 'submit':
            folder.mkdir(mode=0o700, exist_ok=True)
        require(folder.is_dir() and not folder.is_symlink())
    if action == 'submit':
        execute(root, project, board, 'pending')
        put(items / (key + '.json'), row)
        return {'key': key}
    if action == 'settle':
        row = decode(sys.stdin.buffer.read(16385))
        key = disposition(row)
        item = read(items / (key + '.json'))
        require(identity(item, project, board) == key)
        put(receipts / (key + '.json'), dict(row, content=digest(item)))
        return {'key': key}
    require(action == 'pending')
    pending = []
    for receipt in receipts.glob('*.json'):
        require((items / receipt.name).is_file())
    for path in items.glob('*.json'):
        row = read(path)
        key = identity(row, project, board)
        require(path.stem == key)
        receipt = receipts / path.name
        if receipt.exists() or receipt.is_symlink():
            saved = read(receipt)
            require(saved.pop('content') == digest(row) and disposition(saved) == key)
        else:
            pending.append((row['opened'], key))
    return {'items': [key for _, key in sorted(pending)]}


def setup(parser):
    parser.add_argument('directory', type=Path)
    parser.add_argument('project')
    parser.add_argument('board')
    parser.add_argument('operation', choices=('submit', 'pending', 'settle'))


def register(ctx):
    ctx.register_cli_command('runway-intake', 'Manage a private project inbox, never grants', setup, run)


def run(args):
    try:
        answer = execute(args.directory, args.project, args.board, args.operation)
    except (ValueError, TypeError, KeyError, OSError, RecursionError):
        print(json.dumps(dict(authorized=False, error='reconcile')))
        sys.exit(2)
    print(json.dumps(dict(authorized=False, **answer)))


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser()
    setup(parser)
    run(parser.parse_args())
