"""Build a fresh, allowlisted plugin directory with one Desktop ESM."""
from pathlib import Path
import shutil
import sys

FILES = """LICENSE plugin.yaml __init__.py runway.py adviser.py advice_cli.py
intake.py rc5.py upgrade_doctor.py provider_recovery.py staff_runway_brief.py dashboard/manifest.json
dashboard/plugin_api.py dashboard/pinned_ideas.py desktop/plugin.js DESKTOP.md OPERATIONS.md ADVICE.md UPGRADE_DOCTOR.md
HANDOFF.md handoff.py resource_plan.py ready_gate.py blocker_recovery.py initiative_continuity.py
continuity_cli.py rc7_overlap.py rc6_alias_adapter.py rc6_dated_journal.py
rc6_joined_checkpoint.py rc6_projection.py rc6_request_journal.py rc6_selector.py""".split()
DESKTOP_SOURCES = ('desktop/src/entry.js', 'desktop/src/alias_lookup.js', 'desktop/src/pinned_workspace.js')
DESKTOP_OUTPUT = 'desktop/plugin.js'
INSERT = b'// @runway-desktop-features\n'


def local_file(root, name):
    source = root / name
    if not source.is_relative_to(root) or source.resolve() != source or not source.is_file():
        raise ValueError(name)
    return source


def assemble_desktop(root):
    parts = [local_file(root, name).read_bytes() for name in DESKTOP_SOURCES]
    for data in parts:
        data.decode('utf-8')
        if b'\r' in data or not data.endswith(b'\n'):
            raise ValueError('Desktop sources must use LF and end in a newline')
    entry, *features = parts
    if entry.splitlines(keepends=True).count(INSERT) != 1 or entry.count(INSERT) != 1:
        raise ValueError('Expected one Desktop feature insertion marker')
    return entry.replace(INSERT, b'\n'.join(features), 1)


def build(target):
    root = Path(__file__).resolve().parent
    if target.absolute() != target.resolve():
        raise ValueError('Runtime destination must be local and canonical')
    if len(FILES) != len(set(FILES)):
        raise ValueError('Duplicate runtime member')
    sources = {name: local_file(root, name) for name in FILES if name != DESKTOP_OUTPUT}
    desktop = assemble_desktop(root)
    target.mkdir(mode=0o700)
    for name in FILES:
        dest = target / name
        dest.parent.mkdir(exist_ok=True)
        if name == DESKTOP_OUTPUT:
            dest.write_bytes(desktop)
        else:
            shutil.copyfile(sources[name], dest)


if __name__ == '__main__':
    build(Path(sys.argv[1]))
