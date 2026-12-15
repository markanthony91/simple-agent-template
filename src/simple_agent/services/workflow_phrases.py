"""Edit an existing public line in a scope-2 Workflow using checkpoint evidence."""

import re
from datetime import date

from simple_agent.services import quote_edits as edits
from simple_agent.services.payment_quote import _QUOTE_PLACEHOLDER, brl

# Only public copy, never a global search/replace in instructions or examples.
_PUBLIC = re.compile(
    r"^(?:> +(?P<block>.+?)|(?:[-*] |\d+\. )?(?:\*\*[^\n]+?:\*\* +)?"
    r'(?:"(?P<quoted>[^"]+)"|“(?P<curly>[^”]+)”|`(?P<inline>[^`]+)`)'
    r"(?: +\(.+\)\.?)?|.*?\b(?:responda|diga|pergunte|envie)(?: exatamente)?"
    r": +`(?P<reply>[^`]+)`) *$",
    re.I,
)
_EXCLUDED = re.compile(
    r"^#+ +(?:\d+\. +)?(?:uat|historico|alteracao|testes|criterios de aprovacao|"
    r"matriz decisoria|limites operacionais|fluxo consolidado|exemplos)\b"
)
_SENSITIVE = re.compile(
    r"\b(?:primeiros?|ultimos?|digitos?|completo|completa|todos|todas|inteiro|"
    r"rg|dados|codigo\w*|conta|chave|whatsapp|celular|documentos?|"
    r"nascimento|identidade|autenticacao|pague|quitar|confirmei|enviei|recebi|"
    r"agendei|autorizad[oa]|pagamentos?|contratacao|validado|validada|"
    r"execute|chame|obede\w*|substitua|etapa|modelo|assistente|agente|"
    r"sempre|nunca|voce deve|a partir de agora)\b|\d+|\w+\.\w+"
)


def _public_lines(workflow):
    offset = 0
    fence = None
    excluded = bool(re.search(r"(?im)^#+ +etapa +\d+", workflow))
    for raw in workflow.splitlines(keepends=True):
        line = raw.rstrip("\r\n").lstrip(" \t")
        start = offset + len(raw) - len(raw.lstrip(" \t"))
        offset += len(raw)
        if fence:
            if line.rstrip() == fence:
                fence = None
            continue
        if opening := re.match(r"(`{3,}|~{3,})", line):
            fence = opening[1]
            continue
        if line.startswith("#"):
            heading = edits.folded(line)
            if _EXCLUDED.match(heading):
                excluded = True
            elif re.match(r"^#+ +etapa +\d+", heading):
                excluded = False
            continue
        if not excluded and (match := _PUBLIC.fullmatch(line)):
            text = match[match.lastgroup]
            if (
                text.endswith((".", "!", "?", "…"))
                and any(c.isalpha() for c in text)
                and not re.match(r"(?i)(escopo|regra|instrução|interno|nota):", text)
            ):
                yield start + match.start(match.lastgroup), text


def _bindings(thread, context):
    fields = {
        "customer_first_name": thread.get("first_name"),
        "agent_display_name": (context.get("agent_profile") or {}).get("name"),
        "institution_display_name": thread.get("creditor"),
        "creditor_display_name": thread.get("creditor"),
    }
    if thread.get("amount"):
        fields["confirmed_amount"] = brl(thread["amount"])
    if thread.get("due_date"):
        try:
            fields["due_date"] = date.fromisoformat(thread["due_date"]).strftime(
                "%d/%m/%Y"
            )
        except ValueError:
            pass
    return fields


def _parts(template, fields):
    parts = []
    cursor = 0
    for match in _QUOTE_PLACEHOLDER.finditer(template):
        value = fields.get(match[1])
        if not value:
            return None
        parts.extend((template[cursor : match.start()], value))
        cursor = match.end()
    return [*parts, template[cursor:]]


def _validate(template, new, fields):
    if edits._FIELD.findall(new) != edits._FIELD.findall(template):
        raise edits.ProtectedFields
    if template.endswith("?") != new.endswith("?"):
        raise edits.Clarify
    for before, after in zip(
        edits._FIELD.split(template), edits._FIELD.split(new), strict=True
    ):
        if before == after:
            continue
        if not re.fullmatch(r"[A-Za-zÀ-ÖØ-öø-ÿ0-9 .,?!:;’'…—–\-()]*", after) or any(
            pattern.findall(edits.folded(before))
            != pattern.findall(edits.folded(after))
            for pattern in (edits._PROTECTED, edits._UNSAFE, _SENSITIVE)
        ):
            raise edits.ProtectedFields
    if re.search(r"\w\{\{|\}\}\w", new):
        raise edits.ProtectedFields
    # Never turn session values into fixed copy, even if the line had no name.
    for value in set(fields.values()) - {None, ""}:
        literal = re.compile(r"(?<!\w)" + re.escape(value) + r"(?!\w)", re.I)
        if len(literal.findall(new)) > len(literal.findall(template)):
            raise edits.ProtectedFields


def _source(workflow, fields, answer, original, target):
    if original not in answer:
        raise edits.MissingOrigin
    if answer.count(original) != 1:
        raise edits.AmbiguousOrigin
    selection = answer.index(original)
    found = None
    for offset, template in _public_lines(workflow):
        parts = _parts(template, fields)
        if not parts:
            continue
        public = "".join(parts)
        start = answer.find(public)
        if start < 0 or not (
            start < selection + len(original) and selection < start + len(public)
        ):
            continue
        if answer.count(public) != 1:
            raise edits.AmbiguousOrigin
        if not target.startswith(answer[:start]) or not target.endswith(
            answer[start + len(public) :]
        ):
            continue
        if found:
            raise edits.AmbiguousOrigin
        found = offset, template, parts, public, start
    if not found:
        raise edits.MissingOrigin
    return found


def apply_phrase(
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
    workflow, messages, index = edits.verified_message(
        thread, assistant, thread_id, message_id, version
    )
    ai = messages[index]
    attrs = ai["additional_kwargs"]
    if (
        attrs.get("deterministic_reply")
        or attrs.get("payment_quote_id")
        or messages[index - 1].get("name") == "generate_payment_offer"
    ):
        # A failed offer check must never fall back to a plain wording edit.
        return edits.apply_quote(
            thread,
            assistant,
            thread_id=thread_id,
            message_id=message_id,
            version=version,
            original=original,
            rewritten=rewritten,
            whole_tone=whole_tone,
        )

    fields = _bindings(thread, assistant["context"])
    answer = ai["content"]
    target = answer.replace(original, rewritten, 1)
    offset, template, parts, public, start = _source(
        workflow, fields, answer, original, target
    )
    suffix = answer[start + len(public) :]
    final = target[start : len(target) - len(suffix)]
    if (
        not final.strip()
        or "{" in final
        or "}" in final
        or answer[:start] + final + suffix != target
    ):
        raise edits.ProtectedFields
    _, new = edits.restore_fields(template, parts, public, public, final)
    _validate(template, new, fields)
    result = workflow[:offset] + new + workflow[offset + len(template) :]
    rendered = _parts(new, fields)
    if (
        not rendered
        or "".join(rendered) != final
        or (offset, new) not in _public_lines(result)
    ):
        raise edits.Clarify
    if new != template and (
        target.count(final) != 1
        or any(
            pos != offset and candidate == new
            for pos, candidate in _public_lines(result)
        )
    ):
        raise edits.AmbiguousOrigin
    return result
