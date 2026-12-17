from __future__ import annotations

from pathlib import Path
import re

PROJECT_ROOT = Path(__file__).resolve().parents[2]
CONFIG_ROOT = PROJECT_ROOT / "config"
INSTALLMENT_QUOTE_BLOCK = re.compile(
    r"^```installment-quote[ \t]*\r?\n(.*?)^```[ \t]*\r?$",
    re.MULTILINE | re.DOTALL,
)
CASH_QUOTE_BLOCK = re.compile(
    r"^```cash-quote[ \t]*\r?\n(.*?)^```[ \t]*\r?$",
    re.MULTILINE | re.DOTALL,
)

OPENING_GREETING_BLOCK = re.compile(
    r"^```opening-greeting[ \t]*\r?\n(.*?)^```[ \t]*\r?$",
    re.MULTILINE | re.DOTALL,
)
IDENTITY_REQUEST_BLOCK = re.compile(
    r"^```identity-request[ \t]*\r?\n(.*?)^```[ \t]*\r?$",
    re.MULTILINE | re.DOTALL,
)
AGREEMENT_SUMMARY_BLOCK = re.compile(
    r"^```agreement-summary[ \t]*\r?\n(.*?)^```[ \t]*\r?$",
    re.MULTILINE | re.DOTALL,
)
AGREEMENT_EMAIL_BLOCK = re.compile(
    r"^```agreement-email-request[ \t]*\r?\n(.*?)^```[ \t]*\r?$",
    re.MULTILINE | re.DOTALL,
)
# Hide malformed multi-line copy too. Only the delivery renderer validates it.
PAYMENT_EMAIL_SUCCESS_BLOCK = re.compile(
    r"^[ \t]*```payment-email-success[ \t]*\r?\n.*?(?:^[ \t]*```[ \t]*\r?$|\Z)",
    re.MULTILINE | re.DOTALL,
)
AGREEMENT_LABELS_BLOCK = re.compile(
    r"^```agreement-labels[ \t]*\r?\n(.*?)^```[ \t]*\r?$",
    re.MULTILINE | re.DOTALL,
)


def _read_text(path: Path) -> str:
    if not path.exists():
        raise FileNotFoundError(f"Required prompt file not found: {path}")
    return path.read_text(encoding="utf-8").strip()


def load_agent_prompt(
    system_prompt: str | None = None,
    agent_instructions: str | None = None,
    workflow: str | None = None,
) -> str:
    """Load versioned instructions once. None selects defaults; empty workflow disables it.

    Context overrides remain supported. Authorization does NOT depend on these
    prompts: identity, policy, scope and consent checks are enforced by tools.
    """
    base = (system_prompt or "").strip() or _read_text(CONFIG_ROOT / "system_prompt.md")
    rules = (agent_instructions or "").strip() or _read_text(CONFIG_ROOT / "AGENTS.md")
    sections = [base, "# Operational Instructions\n\n" + rules]
    active = (
        _read_text(CONFIG_ROOT / "WORKFLOW.md")
        if workflow is None
        else workflow.strip()
    )
    for block in (
        INSTALLMENT_QUOTE_BLOCK,
        CASH_QUOTE_BLOCK,
        OPENING_GREETING_BLOCK,
        IDENTITY_REQUEST_BLOCK,
        AGREEMENT_SUMMARY_BLOCK,
        AGREEMENT_EMAIL_BLOCK,
        PAYMENT_EMAIL_SUCCESS_BLOCK,
        AGREEMENT_LABELS_BLOCK,
    ):
        active = block.sub("", active)
    active = active.strip()
    if active:
        sections.append("# Active Workflow\n\n" + active)
    return "\n\n".join(sections)
