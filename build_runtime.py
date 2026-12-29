"""Build a fresh local plugin directory. Tests and release checks stay in source."""
from pathlib import Path
import shutil
import sys

FILES = """LICENSE plugin.yaml __init__.py runway.py adviser.py advice_cli.py
intake.py rc5.py upgrade_doctor.py staff_runway_brief.py dashboard/manifest.json
dashboard/plugin_api.py desktop/plugin.js DESKTOP.md OPERATIONS.md ADVICE.md UPGRADE_DOCTOR.md
HANDOFF.md handoff.py resource_plan.py rc6_alias_adapter.py rc6_dated_journal.py
rc6_joined_checkpoint.py rc6_projection.py rc6_request_journal.py rc6_selector.py""".split()


def build(target):
    root = Path(__file__).resolve().parent
    target.mkdir(mode=0o700)
    for name in FILES:
        source = root / name
        if source.resolve() != source or not source.is_file():
            raise ValueError(name)
        dest = target / name
        dest.parent.mkdir(exist_ok=True)
        shutil.copyfile(source, dest)


if __name__ == '__main__':
    build(Path(sys.argv[1]))
