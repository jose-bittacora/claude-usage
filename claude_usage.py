#!/usr/bin/env python3
"""Analiza el consumo de tokens y tiempo de las sesiones de Claude Code.

Lee los transcripts (.jsonl) de <claude_dir>/projects, incluidos los de los
subagentes, y genera una página HTML interactiva que se abre en el navegador.
No llama a Claude ni a ningún servicio externo: todo es local.

Uso:
    python3 claude_usage.py [--claude-dir ~/.claude] [--out informe.html] [--no-open]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import webbrowser
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

# Una llamada a la API cuya espera supere esto se considera un hueco (sesión reanudada, etc.)
MAX_CALL_GAP_MS = 60 * 60 * 1000
PROMPT_PREVIEW_CHARS = 400
# Límite por salida (y entrada) de herramienta en la vista de conversación, para que las páginas no pesen demasiado
TOOL_OUTPUT_MAX_CHARS = 20_000
ATTACHMENT_MAX_CHARS = 4_000
# Librería de markdown que se embebe en cada página de conversación
MARKED_PATH = "vendor/marked.min.js"
# Registros del transcript que no aportan nada a la vista de conversación
CONVERSATION_SKIPPED_TYPES = {
    "file-history-snapshot",
    "file-history-delta",
    "last-prompt",
    "cost-state",
    "atis-latch",
    "ai-title",
    "custom-title",
    "agent-name",
    "api-request",
    "api-request-shape",
    "api-request-blob",
    "queue-operation",
}


def parse_ts(value: str | None) -> float | None:
    """Convierte un timestamp ISO a milisegundos epoch."""
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp() * 1000
    except ValueError:
        return None


@dataclass
class Usage:
    input: int = 0
    cache_write: int = 0
    cache_read: int = 0
    output: int = 0

    @classmethod
    def from_api(cls, usage: dict | None) -> "Usage":
        usage = usage or {}
        return cls(
            input=usage.get("input_tokens") or 0,
            cache_write=usage.get("cache_creation_input_tokens") or 0,
            cache_read=usage.get("cache_read_input_tokens") or 0,
            output=usage.get("output_tokens") or 0,
        )

    def add(self, other: "Usage") -> None:
        self.input += other.input
        self.cache_write += other.cache_write
        self.cache_read += other.cache_read
        self.output += other.output

    def as_list(self) -> list[int]:
        return [self.input, self.cache_write, self.cache_read, self.output]


@dataclass
class Turn:
    """Un prompt (humano o notificación) y todo lo que el agente hizo hasta el siguiente."""

    index: int
    prompt: str
    origin: str
    start: float | None
    end: float | None = None
    duration_ms: float | None = None
    usage: Usage = field(default_factory=Usage)
    sub_usage: Usage = field(default_factory=Usage)
    calls: int = 0
    subagents: int = 0
    wait_ms: float = 0  # tiempo esperando respuesta del usuario (AskUserQuestion, etc.)
    anchor_uuid: str = ""  # uuid del registro con el que empieza el turno (para la vista de conversación)


# Detección de caché invalidada: el prompt previo era grande y casi nada se leyó de caché
CACHE_MISS_MIN_CONTEXT = 20_000
CACHE_MISS_MAX_READ_RATIO = 0.5
CACHE_MISS_MIN_WRITE = 10_000
CACHE_TTL_5M_MS = 5 * 60 * 1000
CACHE_TTL_1H_MS = 60 * 60 * 1000
# Adjuntos que indican un cambio en la lista de herramientas, MCP o skills (cambia el prefijo cacheado)
TOOL_CHANGE_ATTACHMENTS = {
    "deferred_tools_record",
    "deferred_tools_delta",
    "mcp_instructions_delta",
    "skill_listing",
}

# Herramientas cuyo tiempo es espera del usuario, no trabajo del agente
USER_WAIT_TOOLS = {"AskUserQuestion", "ExitPlanMode"}


@dataclass
class Call:
    """Una respuesta de la API (agrupando los bloques del mismo message.id)."""

    message_id: str
    model: str
    start: float | None
    end: float | None
    usage: Usage
    tools: list[str] = field(default_factory=list)
    text: str = ""
    cache_1h: bool = False  # la caché escrita en esta llamada dura 1 h (si no, 5 min)
    events: set[str] = field(default_factory=set)  # sucesos entre la llamada anterior y esta
    counted: bool = True  # False si es una copia de otra sesión (resume/fork)
    miss: dict | None = None  # datos de la invalidación de caché, si la hubo


@dataclass
class Transcript:
    """Resultado de leer un .jsonl (sesión principal o subagente)."""

    path: Path
    session_id: str = ""
    cwd: str = ""
    title: str = ""
    ai_title: str = ""
    kind: str = ""
    first_ts: float | None = None
    last_ts: float | None = None
    turns: list[Turn] = field(default_factory=list)
    calls: list[tuple[Call, int]] = field(default_factory=list)  # (llamada, índice de turno)
    tool_use_turn: dict[str, int] = field(default_factory=dict)  # tool_use_id -> índice de turno
    tool_runs: list[dict] = field(default_factory=list)
    # message.id -> modelo, tokens, tiempo y caché de cada llamada, incluidas las copiadas
    call_meta: dict[str, dict] = field(default_factory=dict)

    def turn_anchors(self) -> dict[str, int]:
        return {t.anchor_uuid: t.index for t in self.turns if t.anchor_uuid}


def content_blocks(message: dict) -> list:
    content = message.get("content")
    if isinstance(content, list):
        return content
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    return []


def prompt_text(message: dict, origin: dict | None = None, full: bool = False) -> str:
    """Texto del prompt; con full=True, completo y sin limpiar (para la vista de conversación)."""
    origin = origin or {}
    if origin.get("kind") == "peer":
        # Informe de vuelta de un subagente
        body = origin.get("handbackReportText") or ""
        text = f"[{origin.get('name') or 'subagente'}] {body}"
        return text if full else text[:PROMPT_PREVIEW_CHARS]
    texts = [b.get("text", "") for b in content_blocks(message) if b.get("type") == "text"]
    text = ("\n\n" if full else " ").join(t.strip() for t in texts if t).strip()
    if "<command-name>" in text:
        # Slash command: mostramos el comando y sus argumentos
        name = text.split("<command-name>", 1)[1].split("</command-name>", 1)[0]
        args = ""
        if "<command-args>" in text:
            args = text.split("<command-args>", 1)[1].split("</command-args>", 1)[0]
        text = f"{name} {args}".strip()
    elif full:
        return text
    elif "<task-notification>" in text and "<summary>" in text:
        text = "[notificación] " + text.split("<summary>", 1)[1].split("</summary>", 1)[0]
    # Quitar etiquetas tipo <local-command-stdout> y espacios repetidos
    text = re.sub(r"</?[a-zA-Z][\w-]*(\s[^>]*)?>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:PROMPT_PREVIEW_CHARS]


def is_prompt(record: dict) -> bool:
    """Un mensaje 'user' que inicia turno: prompt humano, aviso de subagente o notificación."""
    if record.get("type") != "user" or "toolUseResult" in record:
        return False
    if record.get("isMeta") and not record.get("origin"):
        return False
    blocks = content_blocks(record.get("message") or {})
    if any(b.get("type") == "tool_result" for b in blocks):
        return False
    return bool(blocks)


def summarize_tool_input(name: str, data: dict) -> str:
    for key in ("description", "command", "file_path", "pattern", "query", "url", "prompt", "skill"):
        value = data.get(key)
        if isinstance(value, str) and value:
            return value.replace("\n", " ")[:160]
    return ""


def read_transcript(path: Path, seen_messages: set[str]) -> Transcript:
    tr = Transcript(path=path)
    current: Turn | None = None
    turn_index = -1
    calls_by_id: dict[str, Call] = {}
    last_foreign_ts: float | None = None  # timestamp del último registro que no es la respuesta en curso
    open_tools: dict[str, tuple[str, float | None, str]] = {}
    sequence: list[Call] = []  # todas las llamadas en orden, incluidas las copiadas, para comparar cachés
    pending_events: set[str] = set()

    def ensure_turn(ts: float | None, uuid: str = "") -> Turn:
        nonlocal current, turn_index
        if current is None:
            turn_index += 1
            current = Turn(
                index=turn_index,
                prompt="(continuación sin prompt)",
                origin="continuation",
                start=ts,
                anchor_uuid=uuid,
            )
            tr.turns.append(current)
        return current

    with path.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            rtype = rec.get("type")
            ts = parse_ts(rec.get("timestamp"))
            if rec.get("sessionId") and not tr.session_id:
                tr.session_id = rec["sessionId"]
            if rec.get("cwd") and not tr.cwd:
                tr.cwd = rec["cwd"]
            if rec.get("sessionKind") and not tr.kind:
                tr.kind = rec["sessionKind"]
            if rtype == "custom-title":
                tr.title = rec.get("customTitle") or tr.title
            elif rtype == "ai-title":
                tr.ai_title = rec.get("aiTitle") or tr.ai_title
            if ts and rtype in ("user", "assistant", "system", "attachment"):
                tr.first_ts = ts if tr.first_ts is None else min(tr.first_ts, ts)
                tr.last_ts = ts if tr.last_ts is None else max(tr.last_ts, ts)

            if rtype == "system" and rec.get("subtype") == "compact_boundary":
                pending_events.add("compact")
            elif rtype == "attachment" and (rec.get("attachment") or {}).get("type") in TOOL_CHANGE_ATTACHMENTS:
                pending_events.add("tools")
            elif rtype in ("mode", "permission-mode"):
                pending_events.add("mode")

            if is_prompt(rec):
                turn_index += 1
                origin = rec.get("origin") or {}
                current = Turn(
                    index=turn_index,
                    prompt=prompt_text(rec["message"], origin),
                    origin=origin.get("kind") or "human",
                    start=ts,
                    anchor_uuid=rec.get("uuid") or "",
                )
                tr.turns.append(current)
                last_foreign_ts = ts
                continue

            if rtype == "system" and rec.get("subtype") == "turn_duration":
                if current is not None and rec.get("durationMs") is not None:
                    td = rec["durationMs"]
                    # turn_duration a veces cuenta desde antes del prompt: lo acotamos al intervalo real
                    if current.start and ts:
                        td = min(td, max(0, ts - current.start))
                    current.duration_ms = (current.duration_ms or 0) + td
                # El turno termina aquí; lo que venga después sin prompt es una continuación
                current = None
                continue

            if rtype == "assistant":
                msg = rec.get("message") or {}
                mid = msg.get("id") or rec.get("uuid")
                model = msg.get("model") or "?"
                if model == "<synthetic>":
                    continue
                call = calls_by_id.get(mid)
                if call is None:
                    call = Call(message_id=mid, model=model, start=last_foreign_ts, end=ts, usage=Usage())
                    call.events, pending_events = pending_events, set()
                    calls_by_id[mid] = call
                    sequence.append(call)
                    if mid in seen_messages:
                        # Copiado de otra sesión (resume/fork): ya contado allí
                        call.counted = False
                    else:
                        seen_messages.add(mid)
                        turn = ensure_turn(ts, rec.get("uuid") or "")
                        tr.calls.append((call, turn.index))
                        turn.calls += 1
                call.end = ts
                # Cada bloque repite el usage; el último tiene la cifra final de salida
                raw_usage = msg.get("usage") or {}
                new_usage = Usage.from_api(raw_usage)
                if sum(new_usage.as_list()) >= sum(call.usage.as_list()):
                    call.usage = new_usage
                    call.cache_1h = bool((raw_usage.get("cache_creation") or {}).get("ephemeral_1h_input_tokens"))
                if not call.counted:
                    continue
                turn = ensure_turn(ts)
                for block in content_blocks(msg):
                    if block.get("type") == "tool_use":
                        name = block.get("name") or "?"
                        call.tools.append(name)
                        tr.tool_use_turn[block.get("id", "")] = turn.index
                        open_tools[block.get("id", "")] = (
                            name,
                            ts,
                            summarize_tool_input(name, block.get("input") or {}),
                        )
                    elif block.get("type") == "text" and not call.text:
                        call.text = (block.get("text") or "")[:200]
                continue

            if rtype == "user":
                for block in content_blocks(rec.get("message") or {}):
                    if block.get("type") == "tool_result":
                        info = open_tools.pop(block.get("tool_use_id", ""), None)
                        if info and info[1] and ts:
                            if info[0] in USER_WAIT_TOOLS and current is not None:
                                current.wait_ms += max(0, ts - info[1])
                            tr.tool_runs.append(
                                {
                                    "id": block.get("tool_use_id", ""),  # para enlazar con la página de conversación
                                    "tool": info[0],
                                    "ms": max(0, ts - info[1]),
                                    "ts": info[1],
                                    "input": info[2],
                                    "turn": current.index if current else -1,
                                }
                            )
            if ts and rtype in ("user", "system", "attachment"):
                last_foreign_ts = ts

    detect_cache_misses(sequence)
    for call in sequence:
        tr.call_meta[call.message_id] = {
            "id": call.message_id,
            "model": call.model,
            "usage": call.usage.as_list(),
            "ms": call_duration(call),
            "miss": call.miss,
            "copy": not call.counted,
        }

    # Cerrar turnos: fin = inicio del siguiente o última actividad
    for call, idx in tr.calls:
        turn = tr.turns[idx]
        turn.usage.add(call.usage)
        if call.end:
            turn.end = max(turn.end or call.end, call.end)
    # Sin turn_duration (p. ej. subagentes): sumar llamadas a la API y ejecuciones de herramientas,
    # así no cuentan los huecos en los que la sesión estuvo parada
    busy: dict[int, float] = {}
    for call, idx in tr.calls:
        busy[idx] = busy.get(idx, 0) + call_duration(call)
    for run in tr.tool_runs:
        if run["tool"] not in USER_WAIT_TOOLS:
            busy[run["turn"]] = busy.get(run["turn"], 0) + run["ms"]
    for turn in tr.turns:
        if turn.duration_ms is None:
            turn.duration_ms = busy.get(turn.index, 0)
            if turn.start and turn.end:
                turn.duration_ms = min(turn.duration_ms, max(0, turn.end - turn.start))
            continue
        if turn.duration_ms:
            turn.duration_ms = max(0, turn.duration_ms - turn.wait_ms)
    return tr


def detect_cache_misses(sequence: list[Call]) -> None:
    """Marca las llamadas que reescribieron en caché un contexto que debería haberse leído."""
    ttl_ms = CACHE_TTL_5M_MS
    for prev, call in zip(sequence, sequence[1:]):
        if prev.usage.cache_write:
            ttl_ms = CACHE_TTL_1H_MS if prev.cache_1h else CACHE_TTL_5M_MS
        prev_context = prev.usage.input + prev.usage.cache_write + prev.usage.cache_read
        u = call.usage
        if (
            not call.counted
            or prev_context < CACHE_MISS_MIN_CONTEXT
            or u.cache_read >= CACHE_MISS_MAX_READ_RATIO * prev_context
            or u.cache_write < CACHE_MISS_MIN_WRITE
        ):
            continue
        gap_ms = (call.start - prev.end) if call.start and prev.end else 0
        if "compact" in call.events:
            cause = "compact"
        elif call.model != prev.model:
            cause = "model"
        elif gap_ms > ttl_ms:
            cause = "ttl"
        elif "tools" in call.events:
            cause = "tools"
        elif "mode" in call.events:
            cause = "mode"
        else:
            cause = "unknown"
        call.miss = {
            "cause": cause,
            "gap": max(0, gap_ms),
            "ttl": ttl_ms,
            "prev_ctx": prev_context,
            "prev_model": prev.model,
            # Lo que se volvió a escribir y podría haberse leído
            "rewritten": min(u.cache_write, max(0, prev_context - u.cache_read)),
        }


def call_duration(call: Call) -> float:
    if call.start and call.end and 0 <= call.end - call.start <= MAX_CALL_GAP_MS:
        return call.end - call.start
    return 0


def clip(text: str, limit: int) -> tuple[str, bool]:
    """Recorta un texto largo; devuelve el texto y si se recortó."""
    if len(text) <= limit:
        return text, False
    return text[:limit], True


def tool_result_text(block: dict) -> str:
    content = block.get("content")
    if isinstance(content, str):
        return content
    parts = []
    for item in content if isinstance(content, list) else []:
        if not isinstance(item, dict):
            continue
        if item.get("type") == "text":
            parts.append(item.get("text") or "")
        elif item.get("type") == "image":
            parts.append("[imagen]")
        else:
            parts.append(f"[{item.get('type') or '?'}]")
    return "\n".join(parts)


def attachment_text(rec: dict) -> str:
    """Lo que el modelo vio de un adjunto (si está renderizado) o, si no, sus datos."""
    att = rec.get("attachment") or {}
    rendered = rec.get("rendered")
    if isinstance(rendered, list):
        texts = [r.get("content") for r in rendered if isinstance(r, dict) and isinstance(r.get("content"), str)]
        if texts:
            return "\n".join(texts)
    for key in ("text", "content", "prompt"):
        if isinstance(att.get(key), str):
            return att[key]
    rest = {k: v for k, v in att.items() if k != "type"}
    return json.dumps(rest, ensure_ascii=False, indent=2) if rest else ""


def read_conversation(path: Path, call_meta: dict[str, dict], turn_anchors: dict[str, int]) -> list[dict]:
    """Eventos de la conversación completa de un .jsonl, en orden, para la vista de conversación.

    Tipos (clave "k"): turn, user, text, thinking, tool, result, system, attachment.
    """
    events: list[dict] = []
    seen_mids: set[str] = set()
    with path.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            rtype = rec.get("type")
            if rtype in CONVERSATION_SKIPPED_TYPES:
                continue
            ts = parse_ts(rec.get("timestamp"))
            uuid = rec.get("uuid") or ""
            if uuid in turn_anchors:
                events.append({"k": "turn", "i": turn_anchors[uuid], "ts": ts})

            if is_prompt(rec):
                origin = rec.get("origin") or {}
                events.append(
                    {
                        "k": "user",
                        "ts": ts,
                        "origin": origin.get("kind") or "human",
                        "text": prompt_text(rec["message"], origin, full=True),
                    }
                )
                continue

            if rtype == "assistant":
                msg = rec.get("message") or {}
                mid = msg.get("id") or uuid
                first = mid not in seen_mids
                seen_mids.add(mid)
                for block in content_blocks(msg):
                    btype = block.get("type")
                    if btype == "text":
                        event = {"k": "text", "text": block.get("text") or ""}
                    elif btype == "thinking":
                        event = {"k": "thinking", "text": block.get("thinking") or ""}
                    elif btype == "redacted_thinking":
                        event = {"k": "thinking", "text": "(razonamiento cifrado)"}
                    elif btype == "tool_use":
                        data = block.get("input") or {}
                        raw, cut = clip(json.dumps(data, ensure_ascii=False, indent=2), TOOL_OUTPUT_MAX_CHARS)
                        event = {
                            "k": "tool",
                            "id": block.get("id") or "",
                            "name": block.get("name") or "?",
                            "summary": summarize_tool_input(block.get("name") or "", data),
                            "input": raw,
                            "cut": cut,
                        }
                    else:
                        continue
                    event["ts"] = ts
                    if first:
                        # Los metadatos de la llamada van solo en su primer bloque
                        event["meta"] = call_meta.get(mid)
                        first = False
                    events.append(event)
                continue

            if rtype == "user":
                for block in content_blocks(rec.get("message") or {}):
                    btype = block.get("type")
                    if btype == "tool_result":
                        text, cut = clip(tool_result_text(block), TOOL_OUTPUT_MAX_CHARS)
                        events.append(
                            {
                                "k": "result",
                                "ts": ts,
                                "id": block.get("tool_use_id") or "",
                                "text": text,
                                "error": bool(block.get("is_error")),
                                "cut": cut,
                            }
                        )
                    elif btype == "text" and block.get("text"):
                        # Texto inyectado que no inicia turno (contenido de skills, avisos, etc.)
                        text, cut = clip(block["text"], TOOL_OUTPUT_MAX_CHARS)
                        events.append({"k": "system", "ts": ts, "sub": "contexto", "text": text, "cut": cut})
                continue

            if rtype == "system":
                sub = rec.get("subtype") or "system"
                if sub == "turn_duration":
                    continue
                if sub == "compact_boundary":
                    events.append({"k": "system", "ts": ts, "sub": "compact", "text": "La conversación se compactó (resumen)"})
                    continue
                text, cut = clip(str(rec.get("content") or ""), ATTACHMENT_MAX_CHARS)
                events.append({"k": "system", "ts": ts, "sub": sub, "text": text, "cut": cut})
                continue

            if rtype in ("mode", "permission-mode"):
                value = rec.get("mode") or rec.get("permissionMode") or ""
                events.append({"k": "system", "ts": ts, "sub": rtype, "text": value})
                continue

            if rtype == "attachment":
                att = rec.get("attachment") or {}
                if att.get("type") == "queued_command" and isinstance(att.get("prompt"), str):
                    # Mensaje tuyo enviado mientras el agente trabajaba
                    events.append({"k": "user", "ts": ts, "origin": "queued", "text": att["prompt"]})
                    continue
                text, cut = clip(attachment_text(rec), ATTACHMENT_MAX_CHARS)
                events.append({"k": "attachment", "ts": ts, "sub": att.get("type") or "?", "text": text, "cut": cut})
    return events


def miss_summary(calls: list[Call]) -> dict | None:
    misses = [c.miss for c in calls if c.miss]
    if not misses:
        return None
    causes: dict[str, int] = {}
    for m in misses:
        causes[m["cause"]] = causes.get(m["cause"], 0) + 1
    return {"n": len(misses), "rew": sum(m["rewritten"] for m in misses), "causes": causes}


def main_turn_summaries(
    rows: list[dict], tr: Transcript, subagents: list[dict], sub_sources: list[tuple[int, Path, Transcript]], turn_offset: int
) -> dict[int, dict]:
    """Consumo de cada turno de la sesión, con las mismas cifras que la pestaña Mensajes del informe."""
    calls_by_turn: dict[int, list[Call]] = {}
    for call, idx in tr.calls:
        calls_by_turn.setdefault(idx, []).append(call)
    # Las invalidaciones de caché de un subagente cuentan en el turno que lo lanzó, como en el informe
    for a_key, _, sub_tr in sub_sources:
        t_key = subagents[a_key]["turn"]
        if t_key is not None:
            calls_by_turn.setdefault(t_key - turn_offset, []).extend(c for c, _ in sub_tr.calls)
    return {
        row["i"]: {
            "ms": row["ms"],
            "wait": row["wait"],
            "usage": row["usage"].as_list(),
            "sub_usage": row["sub_usage"].as_list(),
            "calls": row["calls"],
            "subagents": row["subagents"],
            "miss": miss_summary(calls_by_turn.get(row["i"], [])),
        }
        for row in rows
    }


def sub_turn_summaries(sub_tr: Transcript) -> dict[int, dict]:
    """Consumo de cada turno de un subagente (normalmente uno; más si se reanudó con SendMessage)."""
    calls_by_turn: dict[int, list[Call]] = {}
    for call, idx in sub_tr.calls:
        calls_by_turn.setdefault(idx, []).append(call)
    return {
        t.index: {
            "ms": t.duration_ms or 0,
            "wait": t.wait_ms,
            "usage": t.usage.as_list(),
            "sub_usage": [0, 0, 0, 0],
            "calls": t.calls,
            "subagents": 0,
            "miss": miss_summary(calls_by_turn.get(t.index, [])),
        }
        for t in sub_tr.turns
    }


def conversation_inputs(path: Path, sub_files: list[Path]) -> list[Path]:
    """Ficheros de los que depende la página de conversación de una sesión."""
    base = Path(__file__).parent
    inputs = [path, base / "conversation.html", base / MARKED_PATH, Path(__file__)]
    for sub in sub_files:
        inputs += [sub, sub.with_suffix(".meta.json")]
    return [p for p in inputs if p.exists()]


def is_up_to_date(out: Path, inputs: list[Path]) -> bool:
    if not out.exists():
        return False
    mtime = out.stat().st_mtime
    return all(p.stat().st_mtime <= mtime for p in inputs)


def project_name(cwd: str, dirname: str) -> str:
    return cwd or dirname


def build_dataset(claude_dir: Path, conv_dir: Path | None = None, report_name: str = "") -> dict:
    """Lee todas las sesiones. Si se indica conv_dir, escribe allí una página de conversación por sesión."""
    projects_dir = claude_dir / "projects"
    if not projects_dir.is_dir():
        sys.exit(f"No existe {projects_dir}")
    if conv_dir is not None:
        conv_dir.mkdir(parents=True, exist_ok=True)
    written = 0

    main_files = sorted(projects_dir.glob("*/*.jsonl"))
    # Procesar en orden cronológico para que el original gane a las copias de un resume
    main_files.sort(key=lambda p: p.stat().st_mtime)
    seen: set[str] = set()

    sessions, turns, subagents, calls, tool_runs = [], [], [], [], []
    total = len(main_files)
    for n, path in enumerate(main_files, 1):
        if n % 50 == 0 or n == total:
            print(f"  Leyendo sesiones {n}/{total}", file=sys.stderr, flush=True)
        session_id = path.stem
        tr = read_transcript(path, seen)
        project = project_name(tr.cwd, path.parent.name)
        s_key = len(sessions)
        first_prompt = next(
            (t.prompt for t in tr.turns if t.origin == "human" and t.prompt and not t.prompt.startswith("/clear")),
            "",
        )
        session = {
            "id": session_id,
            "project": project,
            "title": tr.title or tr.ai_title or first_prompt[:120] or session_id,
            "kind": tr.kind or "interactive",
            "start": tr.first_ts,
            "end": tr.last_ts,
            "active_ms": sum(t.duration_ms or 0 for t in tr.turns),
            "usage": Usage(),
            "sub_usage": Usage(),
            "turns": len(tr.turns),
            "subagents": 0,
            "calls": len(tr.calls),
            "sub_ms": 0,
        }
        for call, idx in tr.calls:
            session["usage"].add(call.usage)
            calls.append(_call_row(call, s_key, len(turns) + idx, None))

        turn_offset = len(turns)
        for t in tr.turns:
            turns.append(
                {
                    "s": s_key,
                    "i": t.index,
                    "prompt": t.prompt,
                    "origin": t.origin,
                    "start": t.start,
                    "ms": t.duration_ms or 0,
                    "wait": t.wait_ms,
                    "usage": t.usage,
                    "sub_usage": t.sub_usage,
                    "calls": t.calls,
                    "subagents": 0,
                }
            )
        for run in tr.tool_runs:
            tool_runs.append({**run, "s": s_key, "a": None, "turn": turn_offset + run["turn"]})

        # Subagentes de esta sesión
        sub_dir = path.parent / session_id / "subagents"
        sub_files = sorted(sub_dir.glob("**/*.jsonl")) if sub_dir.is_dir() else []
        pending_parents: list[tuple[int, str]] = []
        tool_use_to_sub: dict[str, int] = {}
        sub_sources: list[tuple[int, Path, Transcript]] = []
        for sub_path in sub_files:
            meta = {}
            meta_path = sub_path.with_suffix(".meta.json")
            if meta_path.exists():
                try:
                    meta = json.loads(meta_path.read_text(encoding="utf-8"))
                except (json.JSONDecodeError, OSError):
                    meta = {}
            sub_tr = read_transcript(sub_path, seen)
            a_key = len(subagents)
            usage = Usage()
            models: dict[str, int] = {}
            for call, _ in sub_tr.calls:
                usage.add(call.usage)
                models[call.model] = models.get(call.model, 0) + 1
                calls.append(_call_row(call, s_key, None, a_key))
            for run in sub_tr.tool_runs:
                tool_runs.append({**run, "s": s_key, "a": a_key, "turn": None})
            for tool_id in sub_tr.tool_use_turn:
                tool_use_to_sub[tool_id] = a_key
            # Suma de tramos de trabajo: un subagente reanudado días después no cuenta la espera
            duration = sum(t.duration_ms or 0 for t in sub_tr.turns)
            subagents.append(
                {
                    "id": sub_path.stem.removeprefix("agent-"),
                    "s": s_key,
                    "type": meta.get("agentType") or "?",
                    "desc": meta.get("description") or (sub_tr.turns[0].prompt[:120] if sub_tr.turns else ""),
                    "model": max(models, key=models.get) if models else "",
                    "start": sub_tr.first_ts,
                    "ms": duration,
                    "usage": usage,
                    "calls": len(sub_tr.calls),
                    "turn": None,
                    "parent": None,
                }
            )
            pending_parents.append((a_key, meta.get("toolUseId") or ""))
            sub_sources.append((a_key, sub_path, sub_tr))
            session["sub_usage"].add(usage)
            session["sub_ms"] += duration
            session["subagents"] += 1

        # Atribuir cada subagente al turno que lo lanzó (o al subagente padre)
        for a_key, tool_id in pending_parents:
            sub = subagents[a_key]
            if tool_id in tr.tool_use_turn:
                t_key = turn_offset + tr.tool_use_turn[tool_id]
                sub["turn"] = t_key
                turns[t_key]["sub_usage"].add(sub["usage"])
                turns[t_key]["subagents"] += 1
            elif tool_id in tool_use_to_sub:
                sub["parent"] = tool_use_to_sub[tool_id]
        sessions.append(session)

        if conv_dir is not None:
            out = conv_dir / f"{session_id}.html"
            if not is_up_to_date(out, conversation_inputs(path, sub_files)):
                page = {
                    "session": {
                        **{k: session[k] for k in ("id", "project", "title", "kind", "start", "end", "turns", "subagents", "calls")},
                        "ms": session["active_ms"],
                        "sub_ms": session["sub_ms"],
                        "usage": session["usage"].as_list(),
                        "sub_usage": session["sub_usage"].as_list(),
                    },
                    "report": f"../{report_name}" if report_name else "",
                    "turns": main_turn_summaries(turns[turn_offset:], tr, subagents, sub_sources, turn_offset),
                    "events": read_conversation(path, tr.call_meta, tr.turn_anchors()),
                    "subagents": {
                        subagents[a_key]["id"]: {
                            "type": subagents[a_key]["type"],
                            "desc": subagents[a_key]["desc"],
                            "model": subagents[a_key]["model"],
                            "ms": subagents[a_key]["ms"],
                            "usage": subagents[a_key]["usage"].as_list(),
                            "tool": tool_id,
                            "turns": sub_turn_summaries(sub_tr),
                            "events": read_conversation(sub_path, sub_tr.call_meta, sub_tr.turn_anchors()),
                        }
                        for (a_key, sub_path, sub_tr), (_, tool_id) in zip(sub_sources, pending_parents)
                    },
                }
                out.write_text(render_conversation(page), encoding="utf-8")
                written += 1
    if conv_dir is not None:
        print(f"  Conversaciones: {written} generadas, {total - written} sin cambios", file=sys.stderr)
    for row in sessions + turns + subagents:
        row["usage"] = row["usage"].as_list()
        if "sub_usage" in row:
            row["sub_usage"] = row["sub_usage"].as_list()

    return {
        "generated": datetime.now().isoformat(timespec="seconds"),
        "source": str(claude_dir),
        "conv_dir": conv_dir.name if conv_dir is not None else "",
        "sessions": sessions,
        "turns": turns,
        "subagents": subagents,
        "calls": calls,
        "tool_runs": tool_runs,
    }


def _call_row(call: Call, s_key: int, t_key: int | None, a_key: int | None) -> dict:
    return {
        "id": call.message_id,  # para enlazar con su respuesta en la página de conversación
        "s": s_key,
        "t": t_key,
        "a": a_key,
        "model": call.model,
        "start": call.start or call.end,
        "ms": call_duration(call),
        "usage": call.usage.as_list(),
        "tools": call.tools,
        "text": call.text,
        "miss": call.miss,
    }


def render_html(data: dict, template_name: str = "template.html", template: str | None = None) -> str:
    if template is None:
        template = (Path(__file__).parent / template_name).read_text(encoding="utf-8")
    # Escapar "<" evita que textos como "</script>" o "<!--" rompan el <script> de la página
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    return template.replace("/*__DATA__*/null", payload)


def render_conversation(page: dict) -> str:
    base = Path(__file__).parent
    template = (base / "conversation.html").read_text(encoding="utf-8")
    # marked va embebido para que la página formatee el markdown sin conexión.
    # Se inserta antes que los datos para que un texto de la conversación no pueda coincidir con el marcador
    marked = (base / MARKED_PATH).read_text(encoding="utf-8")
    template = template.replace("/*__MARKED__*/", marked)
    return render_html(page, template=template)


def main() -> None:
    parser = argparse.ArgumentParser(description="Informe local de tokens y tiempo de Claude Code")
    parser.add_argument("--claude-dir", default=str(Path.home() / ".claude"), help="Carpeta .claude (por defecto ~/.claude)")
    parser.add_argument("--out", default="claude-usage.html", help="Fichero HTML de salida")
    parser.add_argument("--no-open", action="store_true", help="No abrir el navegador")
    args = parser.parse_args()

    claude_dir = Path(os.path.expanduser(args.claude_dir)).resolve()
    print(f"Analizando {claude_dir}/projects …", file=sys.stderr)
    out = Path(args.out).resolve()
    # Una página de conversación por sesión, en una carpeta junto al informe
    conv_dir = out.parent / f"{out.stem}-sessions"
    data = build_dataset(claude_dir, conv_dir, out.name)
    out.write_text(render_html(data), encoding="utf-8")
    print(
        f"{len(data['sessions'])} sesiones, {len(data['subagents'])} subagentes, "
        f"{len(data['calls'])} llamadas API → {out}",
        file=sys.stderr,
    )
    if not args.no_open:
        webbrowser.open(out.as_uri())


if __name__ == "__main__":
    main()
