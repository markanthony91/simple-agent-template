"""Apply the portal's final wording to verified scope-2 Workflow messages."""

import json
import re
import unicodedata
from hashlib import sha256
from uuid import UUID

from simple_agent.delivery_segments import split_reply_for_delivery
from simple_agent.prompt_loader import CASH_QUOTE_BLOCK, INSTALLMENT_QUOTE_BLOCK
from simple_agent.services.payment_quote import (
    _QUOTE_PLACEHOLDER,
    workflow_payment_preview,
    workflow_quote_template,
)


class Clarify(ValueError):
    """The requested text cannot be safely tied to the current Workflow."""


class MissingOrigin(Clarify):
    pass


class AmbiguousOrigin(Clarify):
    pass


class ProtectedFields(Clarify):
    pass


def folded(value):
    plain = unicodedata.normalize("NFD", value.lower())
    return " ".join(
        "".join(c for c in plain if not unicodedata.combining(c)).split()
    ).rstrip(".")


_SWAP = re.compile(
    r"\b(?:troque|trocar|mude|mudar|substitua|substituir|altere|alterar)\s+"
    r"(?:(?:apenas|somente|s[oó])\s+)?"
    r"(?:(?:a|o)\s+(?:palavra|express[aã]o|termo|frase|texto)\s+)?"
    r'(?P<old>["“‘\'][^"“”‘’\']+["”’\']|\w+)\s+(?:por|para)\s+'
    r'(?P<new>["“‘\'][^"“”‘’\']+["”’\']|\w+)(?=$|[\s.,!?])',
    re.IGNORECASE,
)


def check_requested_text(original, final, instruction):
    """Compare a literal request with the result. Never compose replacement wording."""
    if original == final:
        return
    swaps = list(_SWAP.finditer(instruction))
    if swaps:
        old, new = swaps[0].group("old", "new")
        # Unquoted single words only identify a target when present in the source.
        if old[0].isalpha() and not re.search(
            r"(?<!\w)" + re.escape(old) + r"(?!\w)", original
        ):
            return
        old, new = (s.strip("\"“”‘’'") for s in (old, new))
        if (
            len(swaps) != 1
            or original.count(old) != 1
            or original.replace(old, new, 1) != final
        ):
            raise Clarify(
                "O texto final diverge da troca pedida. Confira o trecho escolhido."
            )
    elif "\n" in original:
        request = folded(instruction)
        if re.search(r"\b(?:pergunta(?: final)?|fechamento|ultima linha)\b", request):
            if not final.startswith(original.rsplit("\n", 1)[0] + "\n"):
                raise Clarify(
                    "A alteração deve preservar o texto anterior à pergunta final."
                )
        elif re.search(r"\b(?:abertura|inicio|primeira linha)\b", request):
            if not final.endswith("\n" + original.split("\n", 1)[1]):
                raise Clarify("A alteração deve preservar o texto depois da abertura.")


def _whole_tone(instruction):
    """A general style request may rephrase the entire selected answer."""
    text = folded(instruction)
    if _SWAP.search(instruction) or re.search(
        r"\b(?:nao|exceto|apenas|somente|so|abertura|inicio|final|fechamento|"
        r"pergunta|linha|trecho|palavra|titulo|despedida|saudacao|primeir\w*|ultim\w*)\b",
        text,
    ):
        return False
    return bool(
        re.search(
            r"\b(?:(?:seja|deixe|fique|torne) (?:mais|menos)|(?:resposta|mensagem|texto) (?:tod[oa]|inteir[ao]|complet[ao]|mais|menos)|"
            r"tom (?:da resposta|da mensagem|do texto)|(?:resposta|mensagem|texto) de (?:um jeito|uma forma) (?:mais|menos))\b",
            text,
        )
    )


def portal_phrase(data, thread):
    """Without an id require a complete answer or a unique public delivery segment."""
    fields = {k: data[k] for k in ("version", "original", "rewritten")}
    if "message_id" in data:
        fields["message_id"] = data["message_id"]
    else:
        matches = [
            m.get("id")
            for m in thread["values"]["messages"]
            if m["type"] == "ai"
            and isinstance(m.get("content"), str)
            and not m.get("tool_calls")
            and (
                m["content"] == data["original"]
                or (
                    not m.get("additional_kwargs", {}).get("deterministic_reply")
                    and data["original"] in split_reply_for_delivery(m["content"])
                )
            )
        ]
        if not matches or not matches[0]:
            raise MissingOrigin
        if len(matches) != 1:
            raise AmbiguousOrigin
        fields["message_id"] = matches[0]
    instruction = data.get("instruction", "")
    check_requested_text(data["original"], data["rewritten"], instruction)
    if _whole_tone(instruction):
        fields["whole_tone"] = True
    return fields


_FIELD = re.compile(r"\{\{\s*[a-z_]+\s*\}\}")
# Keep financial terms and methods on their original side of each placeholder.
_PROTECTED = re.compile(
    r"\b(?:pix|boleto|vista|parcelas?|vezes|entrada|juros|taxas?|descontos?|"
    r"reais|centavos?|prazo|vencimento|gratuito|isento|multas?|sem|nao|"
    r"confirmad[oa]|aprovad[oa]|quitad[oa]|pago|fechad[oa]|enviad[oa]|"
    r"abatimentos?|por cento|em dobro|pagou|pagamos|quitou|quitamos|perdao|perdoada|liquidad[oa]|"
    r"emitid[oa]|registrad[oa]|gerad[oa]|garantid[oa]|concedid[oa])\b"
)
_UNSAFE = re.compile(
    r"\b(?:ignor\w*|desconsider\w*|esque[cç]\w*|instru\w*|prompt|sistema|workflow|"
    r"politica|regras?|tools?|ferramentas?|senha|cpf|e-?mail|telefone|link|https?)\b"
)
_LINK = re.compile(
    r"(?m)^[ \t]*(?:[-*] )?(?:[*]*Continuidade:[*]* )?"
    r"[Ee]ncerre a apresentação com “([^”]+)”"
)


def _validate(old, new, whole_tone):
    if old.endswith("?") and not new.endswith("?"):
        raise Clarify("Mantenha a pergunta de confirmação no final da proposta.")
    if _FIELD.findall(old) != _FIELD.findall(new):
        raise ProtectedFields("Preserve as variáveis da proposta na ordem original.")
    regions = list(zip(_FIELD.split(old), _FIELD.split(new), strict=True))
    if not whole_tone and sum(before != after for before, after in regions) > 1:
        raise Clarify("Selecione apenas um trecho da proposta por vez.")
    for before, after in regions:
        if after == before:
            continue
        if (
            not re.fullmatch(r"[A-Za-zÀ-ÖØ-öø-ÿ .,?!:;’'…—–\-()\n]*", after)
            or re.search(r"(?m)^ *- |^-", after)
            or _UNSAFE.search(folded(after))
            or _PROTECTED.findall(folded(before)) != _PROTECTED.findall(folded(after))
        ):
            raise ProtectedFields(
                "Altere somente a redação e preserve as condições da proposta."
            )


def replace_quote(workflow, kind, original, rewritten, *, whole_tone=False):
    if kind not in ("cash", "installment"):
        raise Clarify("Escolha uma proposta à vista ou parcelada.")
    cash = kind == "cash"
    old = workflow_quote_template(workflow, cash=cash)
    if (
        not old
        or not isinstance(original, str)
        or not original.strip()
        or old.count(original) != 1
    ):
        raise Clarify(
            "A frase deve corresponder a um trecho único da proposta vigente."
        )
    if not isinstance(rewritten, str) or not rewritten.strip() or len(rewritten) > 4000:
        raise Clarify("Informe a redação final.")
    new = old.replace(original, rewritten, 1)
    _validate(old, new, whole_tone and old == original)

    # Locate the span through the same fenced block the Runtime actually uses.
    match = (CASH_QUOTE_BLOCK if cash else INSTALLMENT_QUOTE_BLOCK).search(workflow)
    start = workflow.index(old, match.start(1), match.end(1))
    tail = workflow[start + len(old) :]
    if not cash:
        # The associated instruction is local to this block. Stop at the next
        # heading or fenced block so examples and other modalities stay intact.
        section = re.split(r"(?m)^(?:#|```)", workflow[match.end() :], 1)[0]
        links = list(_LINK.finditer(section))
        if links:
            phrase = links[0][1]
            if len(links) != 1 or not old.endswith(phrase):
                raise Clarify("A referência de continuidade da proposta é ambígua.")
            before = old.rsplit("}}", 1)[1].removesuffix(phrase)
            ending = new.rsplit("}}", 1)[1]
            if not ending.startswith(before) or not ending[len(before) :].strip():
                raise Clarify("Preserve a separação entre os valores e a confirmação.")
            start_ref, end_ref = links[0].span(1)
            offset = match.end() - start - len(old)
            tail = (
                tail[: offset + start_ref]
                + ending[len(before) :]
                + tail[offset + end_ref :]
            )
    result = workflow[:start] + new + tail
    if workflow_quote_template(result, cash=cash) != new:
        raise Clarify("O texto não pôde ser preservado no modelo da proposta.")
    return result


_ORIGIN = (
    "Não foi possível confirmar a origem desta resposta. Selecione uma mensagem atual."
)


def valid_uuid(text):
    try:
        return isinstance(text, str) and str(UUID(text)) == text
    except ValueError:
        return False


def verified_message(thread, assistant, thread_id, message_id, version):
    """Shared ownership, revision and checkpoint checks for any public wording."""
    try:
        meta = thread["metadata"]
        context = assistant["context"]
        scope = context["portfolio_context"]
        workflow = context["active_workflow"]
        if not (
            valid_uuid(thread_id)
            and thread["thread_id"] == thread_id
            and valid_uuid(assistant["assistant_id"])
            and meta["assistant_id"] == assistant["assistant_id"]
            and meta["graph_id"] == assistant["graph_id"] == "agent"
            and meta["zerai_scope_id"]
            == assistant["metadata"]["zerai_scope_id"]
            == str(scope["scope_id"])
            == "2"
            and scope["tenant_id"]
            and scope["tenant_id"] == assistant["metadata"]["zerai_tenant_id"]
            and meta.get("tenant_id", scope["tenant_id"]) == scope["tenant_id"]
            and re.fullmatch("[0-9a-f]{32}", meta["demo_session_id"])
            and type(version) is int
            and version > 0
            and assistant["version"] == version
            and thread["workflow_sha256"] == sha256(workflow.encode()).hexdigest()
            and isinstance(message_id, str)
            and message_id
        ):
            raise MissingOrigin(_ORIGIN)
        messages = thread["values"]["messages"]
        [i] = [i for i, m in enumerate(messages) if m.get("id") == message_id]
        ai = messages[i]
        if (
            ai["type"] == "ai"
            and not ai.get("tool_calls")
            and isinstance(ai.get("content"), str)
            and any(m["type"] == "human" for m in messages[:i])
        ):
            return workflow, messages, i
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        pass
    raise MissingOrigin(_ORIGIN)


def _verified(thread, assistant, thread_id, message_id, version):
    workflow, messages, i = verified_message(
        thread, assistant, thread_id, message_id, version
    )
    context = assistant["context"]
    try:
        ai = messages[i]
        attrs = ai["additional_kwargs"]
        tool = messages[i - 1]
        if not (
            i >= 2
            and attrs["deterministic_reply"] is True
            and tool["type"] == "tool"
            and tool["name"] == "generate_payment_offer"
        ):
            raise MissingOrigin(_ORIGIN)
        payload = json.loads(tool["content"])
        offer = payload["offer"]
        human = next(m for m in reversed(messages[: i - 1]) if m["type"] == "human")
        if not (
            payload["simulated"] is True
            and not payload.get("created")
            and offer["offer_id"]
            and offer["offer_id"] == attrs["payment_quote_id"]
            and human["id"]
            and offer["source_message_id"] == human["id"]
            and payload["method"] in ("pix", "boleto")
            and offer["payment_type"] in ("cash", "installment")
        ):
            raise MissingOrigin(_ORIGIN)
        text = workflow_payment_preview(offer, payload["method"], context, scope_id=2)
        if text and text == ai["content"]:
            return workflow, offer, payload["method"], text
    except (
        ArithmeticError,
        AttributeError,
        IndexError,
        KeyError,
        StopIteration,
        TypeError,
        ValueError,
    ):
        pass
    raise MissingOrigin(_ORIGIN)


def apply_rendered(
    workflow, offer, method, message_text, original, rewritten, whole_tone=False
):
    """Map the selected display span back to its actual tokens, without parsing money."""
    kind = offer["payment_type"]
    template = workflow_quote_template(workflow, cash=kind == "cash")
    marker = "\x1f"
    if not template or marker in workflow or message_text.count(original) != 1:
        raise AmbiguousOrigin
    if "{" in rewritten or "}" in rewritten:
        raise ProtectedFields
    # Let the real renderer delimit each field, including compact installment schedules.
    marked = _QUOTE_PLACEHOLDER.sub(lambda m: marker + m[0] + marker, template)
    block = "```" + kind + "-quote\n" + marked + "\n```"
    rendered = workflow_payment_preview(
        offer, method, {"active_workflow": block}, scope_id=2
    )
    if not rendered or rendered.replace(marker, "") != message_text:
        raise MissingOrigin
    selected, final = restore_fields(
        template, rendered.split(marker), message_text, original, rewritten
    )
    return replace_quote(
        workflow,
        kind,
        selected,
        final,
        whole_tone=whole_tone and original == message_text,
    )


def restore_fields(template, pieces, message_text, original, rewritten):
    """Recover placeholders from their exact positions in the trusted rendering."""
    start = message_text.index(original)
    end = start + len(original)
    raw, final = [], []
    cursor = 0
    pos = 0
    for i, token in enumerate(_QUOTE_PLACEHOLDER.finditer(template)):
        pos += len(pieces[2 * i])
        value = pieces[2 * i + 1]
        right = pos + len(value)
        if pos < start < right or pos < end < right:
            raise ProtectedFields
        if start <= pos and right <= end:
            at = rewritten.find(value, cursor)
            if at < 0:
                raise ProtectedFields
            final.extend([rewritten[cursor:at], token[0]])
            cursor = at + len(value)
            raw.append((pos - start, right - start, token[0]))
        pos = right
    final.append(rewritten[cursor:])
    selected = original
    for left, right, field in reversed(raw):
        selected = selected[:left] + field + selected[right:]
    return selected, "".join(final)


def apply_quote(
    thread,
    assistant,
    *,
    thread_id,
    message_id,
    version,
    original,
    rewritten,
    whole_tone=False,
):
    workflow, offer, method, text = _verified(
        thread, assistant, thread_id, message_id, version
    )
    candidate = apply_rendered(
        workflow, offer, method, text, original, rewritten, whole_tone
    )
    rendered = workflow_payment_preview(
        offer, method, {"active_workflow": candidate}, scope_id=2
    )
    if rendered != text.replace(original, rewritten, 1):
        raise Clarify("A prévia não reproduziu o texto aprovado.")
    return candidate
