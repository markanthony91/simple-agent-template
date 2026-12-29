"""Synthetic RAW policy snapshots read through the same tools used by chat."""

import json
import re
from types import SimpleNamespace

import pytest

from simple_agent.services.offer_policy import fingerprint
from simple_agent.services.session_store import SessionStore
from simple_agent.tools.okf_tools import okf_read, okf_read_section, okf_search

ROOT = "INSTITUTIONS/usedigi"
PATH = ROOT + "/manual.md"
RT = SimpleNamespace(config={"configurable": {"thread_id": "pages"}})
PREFIX = f"OKF_CANONICAL_PATH: {PATH}\n\n"
MARKER = "\n\nOKF_NEXT_OFFSET: "
META = "---\ntype: Knowledge\nstatus: published\nnegotiation:\n  max_installments: 12\n"
AUDIT = (
    "sources:\n"
    + "  - lote-sintetico\n" * 600
    + "raw_batch_sources:\n"
    + "  - origem\n" * 580
)
TABLE = "| Máximo de parcelas | 12 |\n" + "Condição 🟢 " * 3000 + "FIM."
LONG = META + AUDIT + "---\n# Parcelamento\n" + TABLE + "\n# Outro\nPróxima regra"


@pytest.fixture
def publish(isolated, monkeypatch):
    monkeypatch.setenv("OKF_RAW_PILOT_SCOPE_ID", "2")

    def create(body=LONG):
        files = {
            "index.md": "# Raiz",
            ROOT + "/index.md": "[Manual](manual.md)",
            PATH: body,
            "INSTITUTIONS/other/index.md": "[Privado](private.md)",
            "INSTITUTIONS/other/private.md": META + "---\n# Privado\nSigiloso",
        }
        snapshot = isolated.portfolio_snapshot_id(2, "synthetic", "a")
        isolated.cache_portfolio_bundle(snapshot, files)
        with SessionStore().transaction("pages") as session:
            session.update(
                portfolio_scope_id=2,
                portfolio_tenant_id="synthetic",
                snapshot_id=snapshot,
            )
            session["fixture"].update(institution="UseDigi", product="Consignado")
        return snapshot

    return create


def recover(tool, **args):
    offset = 0
    for _ in range(15):
        response = tool.func(path=PATH, runtime=RT, offset=offset, **args)
        assert response.startswith(PREFIX)
        page = response.removeprefix(PREFIX)
        assert len(page) <= 15000
        text, marker, cursor = page.partition(MARKER)
        yield text
        if not marker:
            return
        assert int(cursor) > offset
        offset = int(cursor)
    pytest.fail("pagination did not finish")


def test_whole_markdown_including_audit_and_unicode(publish):
    snapshot = publish()
    assert "".join(recover(okf_read)) == LONG
    assert SessionStore().read("pages")["receipts"][PATH] == {
        "hash": fingerprint(LONG),
        "snapshot_id": snapshot,
    }


def test_section_repeats_conditions_and_reaches_table(publish):
    publish()
    pages = list(recover(okf_read_section, heading="Parcelamento"))
    assert "Máximo de parcelas" in pages[0]
    for page in pages:
        assert "status: published" in page and "max_installments: 12" in page
        assert "okf_read" in page
    assert "".join(page.split("# Parcelamento\n")[1] for page in pages) == TABLE


def test_huge_operational_header_keeps_all_conditions(publish):
    body = META + "conditions: " + "abc" * 6000 + "\n---\n\n# Parcelamento\nRegra"
    publish(body)
    assert "".join(recover(okf_read_section, heading="Parcelamento")) == body


def test_duplicate_heading_uses_search_line(publish):
    publish(
        META
        + "---\n# Prazo\nAnterior\n# Outro\n"
        + "abc " * 4000
        + "\n# Prazo\nSinteticolunar"
    )
    hit = okf_search.func(query="Sinteticolunar", runtime=RT)
    line = int(re.search(r"manual.md:(\d+):", hit)[1])
    args = dict(path=PATH, heading="Prazo", runtime=RT)
    assert "ambiguous" in okf_read_section.func(**args).lower()
    assert PATH not in SessionStore().read("pages")["receipts"]
    assert json.loads(okf_read_section.func(**args, line=line - 2))["error"]
    assert "Sinteticolunar" in okf_read_section.func(**args, line=line)


@pytest.mark.parametrize("offset", [-1, len(LONG), len(LONG) + 1])
def test_invalid_offset_cannot_create_receipt(publish, offset):
    publish()
    assert json.loads(okf_read.func(path=PATH, runtime=RT, offset=offset))["error"]
    assert PATH not in SessionStore().read("pages")["receipts"]


def test_continuation_checks_scope(publish):
    publish()
    offset = int(okf_read.func(path=PATH, runtime=RT).split(MARKER)[1])
    result = okf_read.func(
        path="INSTITUTIONS/other/private.md", runtime=RT, offset=offset
    )
    assert json.loads(result)["error_type"] == "PermissionError"


def test_receipt_distinguishes_document_section_and_skipped_pages(publish):
    publish()
    pages = recover(okf_read)
    next(pages)
    read = SessionStore().read("pages")["okf_last_read"]
    assert read["extent"] == "partial" and read["next_offset"] > 0
    list(pages)
    assert SessionStore().read("pages")["okf_last_read"]["extent"] == "document"
    okf_read_section.func(path=PATH, heading="Outro", runtime=RT)
    assert SessionStore().read("pages")["okf_last_read"]["extent"] == "section"
    okf_read.func(path=PATH, runtime=RT, offset=len(LONG) - 1)
    assert SessionStore().read("pages")["okf_last_read"]["extent"] == "partial"


def test_snapshot_changed_during_read_never_certifies_other_version(
    publish, monkeypatch
):
    from simple_agent.services.okf_service import OKFService

    publish()
    original = OKFService.read_page

    def switch(service, *args, **kwargs):
        result = original(service, *args, **kwargs)
        with SessionStore().transaction("pages") as state:
            state["snapshot_id"] = "different"
        return result

    monkeypatch.setattr(OKFService, "read_page", switch)
    result = okf_read.func(path=PATH, runtime=RT)
    assert result.startswith("{") and json.loads(result)["error"]
    assert PATH not in SessionStore().read("pages")["receipts"]
