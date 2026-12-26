"""Where the corpus, its indexes and a contributor's workspace live (read at run time, so a fresh clone or another
machine needs no code change).

  KAM_HOME        the project root (default: the checkout this package is in). Ledgers, curation files, manifests
                  and eval files are found under it.
  KAM_DB          the base corpus (default: $KAM_HOME/corpus/corpus.sqlite). Opened read-only by the research tools.
  KAM_NORM_DB     the base's skeleton index (default: next to KAM_DB, search_norm.sqlite).
  KAM_WORKSPACE   a contributor's workspace folder (optional). Layout:
                    kam.toml            the base pin (written by `kam workspace init`)
                    sources/*.yaml      one manifest per source copy (kamcorpus.manifest)
                    files/              the downloaded copies (not shared)
                    ws.sqlite           records of the workspace's sources (derived: `kam source add`)
                    ws_norm.sqlite      their skeleton index (derived)
                    ledger/             the contributor's claim ledgers

Every value is read when a function is called, never bound at import.
"""
from __future__ import annotations

import os
from pathlib import Path

_PKG_ROOT = Path(__file__).resolve().parent.parent


def home() -> Path:
    return Path(os.environ["KAM_HOME"]).expanduser().resolve() if os.environ.get("KAM_HOME") else _PKG_ROOT


def corpus_db() -> Path:
    v = os.environ.get("KAM_DB")
    return Path(v).expanduser().resolve() if v else home() / "corpus" / "corpus.sqlite"


def norm_db() -> Path:
    v = os.environ.get("KAM_NORM_DB")
    return Path(v).expanduser().resolve() if v else corpus_db().parent / "search_norm.sqlite"


def workspace() -> Path | None:
    v = os.environ.get("KAM_WORKSPACE")
    return Path(v).expanduser().resolve() if v else None


def ws_db() -> Path | None:
    w = workspace()
    return w / "ws.sqlite" if w else None


def ws_norm_db() -> Path | None:
    w = workspace()
    return w / "ws_norm.sqlite" if w else None


def manifest_dirs() -> list[Path]:
    """Base manifests first, then the workspace's (a workspace manifest with the same id wins)."""
    out = [home() / "corpus" / "manifests"]
    w = workspace()
    if w:
        out.append(w / "sources")
    return [d for d in out if d.is_dir()]


def describe() -> dict:
    w = workspace()
    return {"home": str(home()), "corpus_db": str(corpus_db()), "norm_db": str(norm_db()),
            "workspace": str(w) if w else None,
            "ws_db": str(ws_db()) if w else None,
            "manifest_dirs": [str(d) for d in manifest_dirs()]}
