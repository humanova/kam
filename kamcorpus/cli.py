"""`kam`: one command for the research tools (installed by `uv sync`; or `uv run kam …`).

  kam config                                  where the base, its index and the workspace are (JSON)
  kam workspace init DIR                      a new contributor workspace (then: export KAM_WORKSPACE=DIR)
  kam source add MANIFEST | list | check      register and load a source copy into the workspace; validate manifests
  kam manifest show RECORD_ID                 the date layers and zone a record gets from its source manifest
  kam manifest claim RECORD_ID FROM TO [--layer composed|copied|published] [--caveat later_copy]
  kam search TERM* … [--json] [--counts]      spelling-tolerant search (base + workspace)
  kam timeline TERM* … [--json]               earliest records per period, on the safe date where a manifest exists
  kam screen WORK_ID … | --preset early       fast zero-token pre-screener against Kaikki lemmas
  kam dossier TERM* … [--variants WORD] [--json]
  kam variants WORD … [--json]  |  kam notation FORM … [--json]  |  kam changes … [--json]
  kam quote RECORD_ID 'text' | context RECORD_ID | ref RECORD_ID | new WORD | check [LEDGER …] [--json]

Every tool reads the base read-only. Set KAM_HOME / KAM_DB / KAM_WORKSPACE to point it elsewhere (kamcorpus.config).
"""
from __future__ import annotations

import json
import runpy
import sys

MODULES = {
    "search": "kamcorpus.phase2.search",
    "timeline": "kamcorpus.phase2.timeline",
    "screen": "kamcorpus.research.screener",
    "dossier": "kamcorpus.research.dossier",
    "variants": "kamcorpus.research.variants",
    "notation": "kamcorpus.research.notation",
    "changes": "kamcorpus.research.changes",
    "cite-check": "kamcorpus.phase2.cite_check",
}
LEDGER = {"quote", "context", "ref", "new", "check"}


def _run(module, argv):
    sys.argv = [module] + argv
    try:
        runpy.run_module(module, run_name="__main__", alter_sys=True)
    except SystemExit as e:
        return e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
    return 0


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(__doc__)
        return 0
    cmd, rest = argv[0], argv[1:]
    if cmd == "config":
        from kamcorpus import config
        print(json.dumps(config.describe(), ensure_ascii=False, indent=1))
        return 0
    if cmd == "workspace":
        from kamcorpus import workspace
        return workspace.main(rest)
    if cmd == "source":
        from kamcorpus import manifest, workspace
        if rest[:1] == ["check"]:
            return manifest.main(["check"] + rest[1:])
        return workspace.main(rest)
    if cmd == "manifest":
        from kamcorpus import manifest
        return manifest.main(rest)
    if cmd in LEDGER:
        return _run("kamcorpus.research.ledger", [cmd] + rest)
    if cmd in MODULES:
        return _run(MODULES[cmd], rest)
    print(f"kam: unknown command {cmd!r}\n{__doc__}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
