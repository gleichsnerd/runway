"""Read and submit proposals for an already validated coordinator pin."""
import re
import sqlite3

from fastapi import HTTPException, Request

_INVALID = (ValueError, TypeError, OSError, KeyError, RecursionError, sqlite3.Error)


def read_ideas(box, opt, inbox):
    ideas = []
    if inbox.exists():
        for folder in (inbox / 'items', inbox / 'receipts'):
            box.require(not folder.is_symlink() and folder.is_dir())
        for path in (inbox / 'receipts').glob('*.json'):
            box.require((inbox / 'items' / path.name).is_file())
        for path in (inbox / 'items').glob('*.json'):
            row = box.read(path)
            key = box.identity(row, opt['scope'], opt['slug'])
            box.require(key == path.stem)
            receipt = inbox / 'receipts' / path.name
            state, evidence = 'pending', None
            if receipt.exists() or receipt.is_symlink():
                record = box.read(receipt)
                box.require(record.pop('content') == box.digest(row) and box.disposition(record) == key)
                state, evidence = record['disposition'], record['evidence']
            ideas.append(dict(need=row['need'], opened=row['opened'], state=state, evidence=evidence,
                              id=key, item=row['item']))
    ideas.sort(key=lambda i: (i['state'] != 'pending', -i['opened']))
    return ideas


async def submit_idea(request: Request, box, opt, inbox, clock):
    if request.headers.get('content-type','').split(';')[0].strip() != 'application/json':
        raise HTTPException(415, 'JSON required')
    try:
        raw = bytearray()
        async for part in request.stream():
            box.require(len(raw)+len(part) <= 8192)
            raw.extend(part)
        data = box.decode(raw)
        box.require(set(data) == {'item', 'idea'} and isinstance(data['idea'], str))
        box.require(isinstance(data['item'], str) and re.fullmatch('[a-f0-9]{32}', data['item']))
        # One freeform entry; the planner and refinement supply acceptance criteria later.
        # Collapse Python whitespace first; the page mirrors this and intake.acceptable().
        row = dict(item=data['item'], need=' '.join(data['idea'].split()), acceptance='',
                   project=opt['scope'], board=opt['slug'], source='desktop', opened=int(clock()))
        point = box.refused(row['need'])
        if point is not None:
            # Only a code point is echoed, never submitted text.
            raise HTTPException(400, f"Contains a character Runway can't accept (U+{point:04X})")
        key = box.identity(row, opt['scope'], opt['slug'])
    except _INVALID:
        raise HTTPException(400, 'Invalid idea') from None
    try:
        path = inbox / 'items' / (key + '.json')
        box.require(not path.parent.is_symlink())
        if path.exists():
            row['opened'] = box.read(path)['opened']
        result = box.execute(inbox, opt['scope'], opt['slug'], 'submit', submission=row)
        return dict(result, authorized=False)
    except _INVALID:
        raise HTTPException(409, 'Reconcile the existing inbox before retrying') from None
