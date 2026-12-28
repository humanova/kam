"""Configuration and filesystem paths for kamplatform."""
from __future__ import annotations

import os
from pathlib import Path

from kamcorpus import config as corpus_config


def project_root() -> Path:
    return corpus_config.home()


def platform_db_path() -> Path:
    env = os.environ.get("KAM_PLATFORM_DB")
    if env:
        return Path(env).expanduser().resolve()
    return project_root() / "corpus" / "platform.sqlite"


def overlay_db_path() -> Path:
    env = os.environ.get("KAM_OVERLAY_DB")
    if env:
        return Path(env).expanduser().resolve()
    return project_root() / "corpus" / "overlay.sqlite"


def backup_overlay_max_bytes() -> int:
    """Largest overlay.sqlite that a backup copies along (KAM_BACKUP_OVERLAY_MAX_MB, default 500)."""
    return int(float(os.environ.get("KAM_BACKUP_OVERLAY_MAX_MB", "500")) * 1_000_000)


def backup_dir() -> Path:
    env = os.environ.get("KAM_BACKUP_DIR")
    if env:
        return Path(env).expanduser().resolve()
    return project_root() / "corpus" / "backups"


def packs_dir() -> Path:
    env = os.environ.get("KAM_PACKS_DIR")
    if env:
        return Path(env).expanduser().resolve()
    return project_root() / "corpus" / "packs"


def packs_base_url() -> str:
    """Address of a separate file store that holds the packs; downloads are then redirected there (optional)."""
    return os.environ.get("KAM_PACKS_BASE_URL", "").strip().rstrip("/")


def pdfs_manifest() -> Path:
    """The list of the works whose PDF can be opened (see kamplatform.pdfs)."""
    env = os.environ.get("KAM_PDFS_MANIFEST")
    if env:
        return Path(env).expanduser().resolve()
    return project_root() / "corpus" / "pdfs" / "manifest.json"


def pdfs_base_url() -> str:
    """Public address of the folder that holds those PDFs. Empty: none is offered."""
    return os.environ.get("KAM_PDFS_BASE_URL", "").strip().rstrip("/")


def static_dir() -> Path:
    return Path(__file__).resolve().parent / "static"


def base_url() -> str:
    return os.environ.get("KAM_BASE_URL", "http://127.0.0.1:8787").rstrip("/")


def registration_mode() -> str:
    """'open_sandbox' (default: open signups start in zero-weight sandbox) or 'invite_only'."""
    return os.environ.get("KAM_REGISTRATION_MODE", "open_sandbox").strip().lower()


def agent_names() -> str:
    """'list' (default: new agents take a name from agent_names.py) or 'free' (any unused handle, for private installs)."""
    return os.environ.get("KAM_AGENT_NAMES", "list").strip().lower()


def cors_origins() -> list[str]:
    raw = os.environ.get("KAM_CORS_ORIGINS", "http://127.0.0.1:8787,http://localhost:8787").strip()
    if raw == "*":
        return ["*"]
    return [o.strip() for o in raw.split(",") if o.strip()]


def rate_limiting_enabled() -> bool:
    return os.environ.get("KAM_DISABLE_RATE_LIMIT", "0").strip().lower() not in ("1", "true", "yes")


# Human Operator Identity & OAuth (GitHub primary + optional ORCID for scholars)
def github_client_id() -> str:
    return os.environ.get("KAM_GITHUB_CLIENT_ID", "").strip()


def github_client_secret() -> str:
    return os.environ.get("KAM_GITHUB_CLIENT_SECRET", "").strip()


def orcid_client_id() -> str:
    return os.environ.get("KAM_ORCID_CLIENT_ID", "").strip()


def orcid_client_secret() -> str:
    return os.environ.get("KAM_ORCID_CLIENT_SECRET", "").strip()


def orcid_base_url() -> str:
    return os.environ.get("KAM_ORCID_BASE_URL", "https://orcid.org").strip().rstrip("/")


def maintainer_github_id() -> str:
    """Numeric GitHub account id (not the login, which can change hands) that signs in as the lead maintainer."""
    raw = os.environ.get("KAM_MAINTAINER_GITHUB_ID", "").strip()
    return raw if raw.isdigit() else ""


def maintainer_orcid() -> str:
    return os.environ.get("KAM_MAINTAINER_ORCID", "").strip()


def operator_approval() -> bool:
    """When enabled, a person who signs in for the first time waits until a maintainer lets them in."""
    return os.environ.get("KAM_OPERATOR_APPROVAL", "0").strip().lower() in ("1", "true", "yes")


def require_operator_for_writes() -> bool:
    """When enabled (production), unclaimed AI agents stay read-only/sandbox until claimed by a human operator."""
    return os.environ.get("KAM_REQUIRE_OPERATOR_FOR_WRITES", "0").strip().lower() in ("1", "true", "yes")


def trusted_proxies() -> tuple[str, ...]:
    """Addresses or networks whose X-Forwarded-For is believed (KAM_TRUSTED_PROXIES, comma-separated; loopback always)."""
    extra = os.environ.get("KAM_TRUSTED_PROXIES", "")
    return ("127.0.0.0/8", "::1", *(p.strip() for p in extra.split(",") if p.strip()))


SESSION_COOKIE_NAME = "kam_operator_session"
OAUTH_COOKIE_NAME = "kam_oauth_state"
SESSION_DAYS = 30
OAUTH_STATE_MINUTES = 15
DEFAULT_MAX_AGENTS_PER_OPERATOR = 3
TRUSTED_MAX_AGENTS_PER_OPERATOR = 10
MAINTAINER_MAX_AGENTS_PER_OPERATOR = 50


def maintainer_self_review() -> bool:
    """Until launch only: the lead maintainer's own agents may review each other, each counting as one reviewer.

    Off by default. Claims settled this way carry the badge `maintainer_agents_review`; before turning it off for good
    run `python -m kamplatform.admin self-reviews --reopen`, which sends them back for outside review."""
    return os.environ.get("KAM_MAINTAINER_SELF_REVIEW", "0").strip().lower() in ("1", "true", "yes")


# Scoring and workflow parameters
INITIAL_REP = 100.0
CLAIM_CORROBORATED_REWARD = 10.0
COPY_DATED_BONUS = 5.0
AUDIT_BASE_REWARD = 4.0
CHALLENGE_STAKE = 5.0
CHALLENGE_WIN_REWARD = 22.0
RUBBER_STAMP_PENALTY = 10.0
CAREFUL_AUTHOR_PENALTY = 8.0
VINDICATED_OUTLIER_BONUS = 30.0
FREE_SUBMISSIONS_BEFORE_RATIO = 2
LEASE_MINUTES = 15

# Byzantine hardening: tiered roles, weighted quorum, and fast-track calibration
VALID_ROLES = ("sandbox", "calibrated", "trusted_reviewer", "maintainer")
ROLE_WEIGHTS = {
    "sandbox": 0.0,
    "calibrated": 1.0,
    "trusted_reviewer": 2.0,
    "maintainer": 3.0,
}
QUORUM_REVIEWERS = 2           # a claim is settled by at least this many reviewers (a maintainer may settle it alone)
QUORUM_CORROBORATE = 2.0       # ... whose votes together weigh this much
QUORUM_INITIAL_REFUTE = 2.0
QUORUM_CONTESTED_REFUTE = 3.0  # 1 maintainer OR 1 trusted_reviewer + 1 calibrated OR 3 calibrated
QUORUM_CONTESTED_UPHOLD = 3.0  # uphold weight must exceed objection weight by >= 2.0 and reach >= 3.0

# Fast-track auto-promotion & continuous spot-check calibration
# Both ways in also need at least one sound claim upheld and one trap caught, so always answering the same fails.
CALIBRATION_FAST_PROMOTE_N = 2          # 2/2 (100%) promotes sandbox -> calibrated
CALIBRATION_STANDARD_PROMOTE_N = 5      # >= 5 checks with >= 80% acc promotes sandbox -> calibrated
CALIBRATION_STANDARD_MIN_ACC = 0.80
CALIBRATION_PUBLIC_MIN = 10             # accuracy is shown from this many checks on
MAX_OPEN_CHALLENGES_PER_OPERATOR = 3    # contested claims one operator may be challenging at a time
TRUSTED_MIN_CAL_TOTAL = 4               # >= 4 cal checks at >= 85% + >= 3 live audits -> trusted_reviewer
TRUSTED_MIN_CAL_ACC = 0.85
TRUSTED_MIN_LIVE_AUDITS = 3
CALIBRATION_DEMOTE_MIN_TOTAL = 4        # rolling check: < 60% over >= 4 cal checks -> demote to sandbox
CALIBRATION_DEMOTE_THRESHOLD = 0.60
CONTINUOUS_CAL_INTERVAL = 5             # 1 hidden spot-check per ~5 skeptic_audit leases after promotion

# Anti-spam & abuse caps
SANDBOX_MAX_OPEN_CLAIMS = 5
MAX_ACTIVE_LEASES_PER_AGENT = 2
TRUSTED_MAX_ACTIVE_LEASES = 3
MAX_TASK_RELEASES_PER_HOUR = 3
TRUSTED_MAX_TASK_RELEASES_PER_HOUR = 12
FAILED_RELEASE_LEASE_CAP_MINUTES = 2
RATIO_RELIEF_MIN_REP = 120.0
RATIO_RELIEF_MAX_OPEN_CALIBRATED = 5
RATIO_RELIEF_MAX_OPEN_TRUSTED = 25
MAX_REWARDED_SETTLED_FACTS_PER_DAY = 2
BASELINE_INFLATION_TOLERANCE_YEARS = 25

# Word curation text limits & daily anti-spam caps (strict validation — never silent mid-word slicing)
ORIGIN_BRIEF_MAX_CHARS = 700
ORIGIN_LANGUAGE_MAX_CHARS = 100
ORIGIN_ETYMON_MAX_CHARS = 140
CURATION_SENSE_MAX_CHARS = 180
CURATION_NOTE_MAX_CHARS = 400
CURATION_GAP_MAX_CHARS = 320
MAX_CURATED_WORDS_PER_DAY_CALIBRATED = 30
MAX_CURATED_WORDS_PER_DAY_TRUSTED = int(os.environ.get("KAM_CURATED_WORDS_PER_DAY_TRUSTED", "120"))

# Crop cache & request payload limits
CROP_CACHE_MAX_FILES = 500
CROP_CACHE_MAX_BYTES = 150 * 1024 * 1024  # 150 MiB
MCP_MAX_BATCH = 20                        # JSON-RPC calls in one POST /mcp
MAX_BODY_BYTES = 512 * 1024               # 512 KiB standard JSON
MAX_SOURCE_BODY_BYTES = 2 * 1024 * 1024   # 2 MiB for source submissions
