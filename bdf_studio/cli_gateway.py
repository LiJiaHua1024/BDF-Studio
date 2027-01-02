"""Hierarchical progressive-disclosure CLI layer for bdf-tool.

Shares the exact same tool catalog, musical unit translator, declarative pipeline,
and field projection engine as bdf-mcp so coding agents with shell access can use
``bdf-tool --help`` -> ``bdf-tool <domain> --help`` -> ``bdf-tool <domain> <action> --help``
with zero permanent MCP context overhead while keeping all legacy flat CLI commands working.
"""
from __future__ import annotations

import asyncio
import difflib
import inspect
import json
import sys
from pathlib import Path
from typing import Any, get_args, get_origin

from bdf_studio.mcp_catalog import DOMAIN_BY_ID, DOMAINS, get_catalog, resolve_tool_name
from bdf_studio.mcp_gateway import (
    GatewayError,
    _exact_scalar_kind,
    _get_callable,
    bdf_call_impl,
    bdf_help_impl,
    musical_convert_impl,
)


def _domain_alias_map() -> dict[str, str]:
    mapping: dict[str, str] = {}
    for d in DOMAINS:
        mapping[d.id] = d.id
        mapping[d.id.replace("_", "-")] = d.id
    return mapping


def _format_top_help() -> str:
    catalog = get_catalog()
    counts: dict[str, int] = {}
    for entry in catalog.values():
        counts[entry.domain] = counts.get(entry.domain, 0) + 1

    lines = [
        "BDF Studio CLI (bdf-tool) — Progressive-Disclosure Music Production Workstation",
        "",
        "Usage:",
        "  bdf-tool <domain> --help                       List operations in one domain",
        "  bdf-tool <domain> <action> --help              Show full parameter schema & example",
        "  bdf-tool <domain> <action> [--key value ...]   Run an operation with unified musical units",
        f"  bdf-tool help [topic] [--query TEXT]           Search or inspect all {len(catalog)} tools (EN / 中文)",
        "  bdf-tool call [tool] [--args JSON | --steps JSON] [--select a,b] [--raw-units]",
        "  bdf-tool convert [--project ID] [--positions ...] [--durations ...] [--pitches ...] [--chords ...] [--ruler]",
        "",
        f"Domains ({len(catalog)} operations across {len(DOMAINS)} domains):",
    ]
    for d in DOMAINS:
        n = counts.get(d.id, 0)
        lines.append(f"  {d.id:<14} ({n:>2})  {d.title} ({d.zh_title})")
    lines.extend([
        "",
        "Canonical Musical Units (raw ticks / seconds / MIDI integers are also accepted):",
        "  Position : 1-based 'bar:beat' ('1:1', '3:2.5', '3:2:3'), '12.5s', '500ms', '4 beats', '960t'",
        "  Duration : '1/4', '1/8.', '1/8t', '1/2+1/8', '2 bars', '1.5 beats', '2.5s'",
        "  Pitch    : 'C4' (=60), 'F#4' (=66), 'Bb3' (=58)  |  Chords: 'Am7', 'F#m7/C#'  |  Meter: '3/4'",
        "  Notes    : In batch-add-notes, omit 'start' to continue from previous note; use {'rest':'1/8'} for rests.",
        "",
        "Notes:",
        "  - Pass JSON objects/arrays via --args '{...}', --args-file path.json, or --flag @file.json.",
        "  - Use --select id,bpm,tracks[].id to trim large JSON outputs.",
        "  - Legacy flat commands (e.g. 'bdf-tool create-project', 'bdf-tool add-note') remain supported.",
    ])
    return "\n".join(lines)


def _format_domain_help(domain_id: str) -> str:
    d = DOMAIN_BY_ID[domain_id]
    catalog = get_catalog()
    entries = [e for e in catalog.values() if e.domain == domain_id]
    lines = [
        f"Domain: {d.id} — {d.title} ({d.zh_title})",
        f"{d.summary}",
        "",
        f"Usage: bdf-tool {d.id} <action> [--help | --key value ... | --args '{{...}}']",
        "",
        f"Actions ({len(entries)}):",
    ]
    for e in entries:
        flags = []
        if e.destructive:
            flags.append("destructive")
        if e.long_running:
            flags.append("long-running")
        tag = f" [{', '.join(flags)}]" if flags else ""
        lines.append(f"  {e.action:<34} {e.summary}{tag}")
    lines.extend([
        "",
        f"Inspect exact parameters: bdf-tool {d.id} <action> --help",
    ])
    return "\n".join(lines)


def _load_json_arg(raw: str) -> Any:
    text = raw.strip()
    if text == "-":
        text = sys.stdin.read()
    elif text.startswith("@"):
        text = Path(text[1:]).read_text(encoding="utf-8")
    return json.loads(text)


_BOOL_TRUE = frozenset({"true", "1", "yes"})
_BOOL_FALSE = frozenset({"false", "0", "no"})
_BOOL_LITERALS = _BOOL_TRUE | _BOOL_FALSE


def _parse_bool_literal(raw: str, flag: str) -> bool:
    low = raw.strip().lower()
    if low in _BOOL_TRUE:
        return True
    if low in _BOOL_FALSE:
        return False
    raise ValueError(f"flag {flag} expects true or false, got {raw!r}")


def _cli_param_kind(annotation: Any, *, unit: str | None = None) -> str | None:
    """Classify a tool parameter annotation as 'bool', 'int', 'float', 'str', 'json_str', or None."""
    if unit == "json_str":
        return "json_str"
    scalar = _exact_scalar_kind(annotation)
    if scalar is not None:
        return scalar
    if annotation is inspect._empty:
        return None
    if annotation is str:
        return "str"
    if isinstance(annotation, str):
        raw = annotation.strip()
        if any(ch in raw for ch in ("[", "(", ",")):
            return None
        parts = [p.strip() for p in raw.split("|") if p.strip() and p.strip() != "None"]
        if parts == ["str"]:
            return "str"
        return None
    origin = get_origin(annotation)
    if origin is not None and str(origin) in {"typing.Union", "<class 'types.UnionType'>"}:
        non_none = [a for a in get_args(annotation) if a is not type(None)]
        if non_none == [str]:
            return "str"
    return None


def _inspect_tool_param_kinds(
    tool_name: str,
    extra_param_kinds: dict[str, str | None] | None = None,
) -> tuple[dict[str, str | None], set[str], set[str]]:
    """Return (param_kinds, bool_params, non_bool_params) for a catalog tool and its aliases."""
    kinds: dict[str, str | None] = {}
    bool_params: set[str] = set()
    non_bool_params: set[str] = set()

    resolved = resolve_tool_name(tool_name) if tool_name else None
    catalog = get_catalog()
    entry = catalog.get(resolved) if resolved else None
    if entry is not None:
        try:
            fn = _get_callable(entry.name)
            sig = inspect.signature(fn)
        except Exception:
            sig = None
        if sig is not None:
            for pname, param in sig.parameters.items():
                pspec = entry.params.get(pname)
                kind = _cli_param_kind(param.annotation, unit=(pspec.unit if pspec else None))
                kinds[pname] = kind
                if kind == "bool":
                    bool_params.add(pname)
                else:
                    non_bool_params.add(pname)
        for alias, target in entry.aliases.items():
            if target.startswith("__"):
                kinds.setdefault(alias, "str")
                non_bool_params.add(alias)
            elif target in kinds:
                kinds[alias] = kinds[target]
                if target in bool_params:
                    bool_params.add(alias)
                else:
                    non_bool_params.add(alias)

    if extra_param_kinds:
        for k, v in extra_param_kinds.items():
            kinds[k] = v
            if v == "bool":
                bool_params.add(k)
                non_bool_params.discard(k)
            else:
                non_bool_params.add(k)
                bool_params.discard(k)

    return kinds, bool_params, non_bool_params


def _parse_flag_value(raw: str, *, param_kind: str | None = None) -> Any:
    if param_kind == "str":
        return raw
    text = raw.strip()
    if param_kind == "json_str":
        if text.startswith("@"):
            return Path(text[1:]).read_text(encoding="utf-8")
        return raw
    if param_kind == "bool":
        low = text.lower()
        if low in _BOOL_TRUE:
            return True
        if low in _BOOL_FALSE:
            return False
        return raw
    if param_kind in {"int", "float"}:
        if text.lower() == "null":
            return None
        return raw
    if text.startswith("@"):
        return json.loads(Path(text[1:]).read_text(encoding="utf-8"))
    if (text.startswith("{") and text.endswith("}")) or (text.startswith("[") and text.endswith("]")):
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return raw
    low = text.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if low == "null":
        return None
    return raw


def _parse_csv_or_json_list(raw: str) -> list[Any]:
    text = raw.strip()
    if not text:
        return []
    if text.startswith("[") or text.startswith("@"):
        val = _load_json_arg(text)
        if not isinstance(val, list):
            raise ValueError(f"expected JSON array, got {type(val).__name__}")
        return val
    return [item.strip() for item in text.split(",") if item.strip()]


def _parse_dynamic_flags(
    tokens: list[str],
    *,
    tool_name: str = "",
    extra_param_kinds: dict[str, str | None] | None = None,
) -> tuple[dict[str, Any], list[str] | None, bool, list[dict[str, Any]] | None]:
    param_kinds, bool_params, non_bool_params = _inspect_tool_param_kinds(
        tool_name, extra_param_kinds=extra_param_kinds
    )
    args: dict[str, Any] = {}
    select: list[str] | None = None
    human_units = True
    steps: list[dict[str, Any]] | None = None

    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if not tok.startswith("--"):
            raise ValueError(
                f"unexpected positional argument {tok!r}; pass named flags like --project-id <id> or --args '{{...}}'"
            )
        if "=" in tok:
            flag, inline_val = tok[2:].split("=", 1)
            has_inline = True
        else:
            flag = tok[2:]
            inline_val = ""
            has_inline = False

        key = flag.replace("-", "_")
        if key == "raw_units":
            human_units = False
            i += 1
            continue
        if key == "human_units":
            if has_inline:
                human_units = _parse_bool_literal(inline_val, tok)
                i += 1
            elif i + 1 < len(tokens) and tokens[i + 1].strip().lower() in _BOOL_LITERALS:
                human_units = _parse_bool_literal(tokens[i + 1], tok)
                i += 2
            else:
                human_units = True
                i += 1
            continue
        if key == "no_human_units":
            human_units = False
            i += 1
            continue
        if key == "select":
            val = inline_val if has_inline else _consume_next(tokens, i, tok)
            if not has_inline:
                i += 1
            select = [str(s) for s in _parse_csv_or_json_list(val)]
            i += 1
            continue
        if key == "args":
            val = inline_val if has_inline else _consume_next(tokens, i, tok)
            if not has_inline:
                i += 1
            parsed = _load_json_arg(val)
            if not isinstance(parsed, dict):
                raise ValueError("--args must decode to a JSON object")
            args.update(parsed)
            i += 1
            continue
        if key == "args_file":
            val = inline_val if has_inline else _consume_next(tokens, i, tok)
            if not has_inline:
                i += 1
            parsed = json.loads(Path(val).read_text(encoding="utf-8"))
            if not isinstance(parsed, dict):
                raise ValueError("--args-file must contain a JSON object")
            args.update(parsed)
            i += 1
            continue
        if key == "steps":
            val = inline_val if has_inline else _consume_next(tokens, i, tok)
            if not has_inline:
                i += 1
            parsed = _load_json_arg(val)
            if not isinstance(parsed, list):
                raise ValueError("--steps must decode to a JSON array")
            steps = parsed
            i += 1
            continue
        if key == "steps_file":
            val = inline_val if has_inline else _consume_next(tokens, i, tok)
            if not has_inline:
                i += 1
            parsed = json.loads(Path(val).read_text(encoding="utf-8"))
            if not isinstance(parsed, list):
                raise ValueError("--steps-file must contain a JSON array")
            steps = parsed
            i += 1
            continue

        # Standard boolean --no-foo negation when not itself a registered parameter name
        if (
            key not in param_kinds
            and key.startswith("no_")
            and not has_inline
            and (i + 1 >= len(tokens) or tokens[i + 1].startswith("--"))
        ):
            args[key[3:]] = False
            i += 1
            continue

        pkind = param_kinds.get(key)
        if has_inline:
            args[key] = _parse_flag_value(inline_val, param_kind=pkind)
            i += 1
            continue

        if key in non_bool_params:
            val_tok = _consume_next(tokens, i, tok)
            args[key] = _parse_flag_value(val_tok, param_kind=pkind)
            i += 2
            continue

        if key in bool_params:
            if i + 1 < len(tokens) and tokens[i + 1].strip().lower() in _BOOL_LITERALS:
                args[key] = _parse_bool_literal(tokens[i + 1], tok)
                i += 2
            else:
                args[key] = True
                i += 1
            continue

        if i + 1 < len(tokens) and not tokens[i + 1].startswith("--"):
            args[key] = _parse_flag_value(tokens[i + 1], param_kind=pkind)
            i += 2
            continue
        # Bare unknown flag without value -> boolean True (gateway validates & suggests)
        args[key] = True
        i += 1

    return args, select, human_units, steps


def _consume_next(tokens: list[str], idx: int, flag: str) -> str:
    if idx + 1 >= len(tokens):
        raise ValueError(f"flag {flag} requires a value")
    return tokens[idx + 1]


def _sync_mcp_data_dir(data_dir: Path) -> None:
    from bdf_studio import mcp_server

    target = Path(data_dir)
    if Path(mcp_server.DATA) != target:
        mcp_server.DATA = target


def _run_help_command(rest: list[str]) -> None:
    topic = ""
    query = ""
    limit = 12
    i = 0
    while i < len(rest):
        tok = rest[i]
        if tok in {"-h", "--help"}:
            print(_format_top_help())
            return
        if tok in {"--query", "-q"}:
            query = _consume_next(rest, i, tok)
            i += 2
        elif tok.startswith("--query="):
            query = tok.split("=", 1)[1]
            i += 1
        elif tok == "--limit":
            limit = int(_consume_next(rest, i, tok))
            i += 2
        elif tok.startswith("--limit="):
            limit = int(tok.split("=", 1)[1])
            i += 1
        elif not tok.startswith("-") and not topic:
            topic = tok
            i += 1
        elif not tok.startswith("-"):
            topic = f"{topic} {tok}"
            i += 1
        else:
            raise ValueError(f"unknown help flag: {tok}")
    print(bdf_help_impl(topic=topic, query=query, limit=limit))


def _run_convert_command(rest: list[str]) -> None:
    if any(t in {"-h", "--help"} for t in rest):
        print(bdf_help_impl(topic="musical_convert"))
        return
    args, _, _, _ = _parse_dynamic_flags(
        rest,
        tool_name="musical_convert",
        extra_param_kinds={"project": "str", "at": "str", "ruler": "bool"},
    )
    project_id = str(args.pop("project_id", args.pop("project", "")) or "")
    positions = args.pop("positions", None)
    if isinstance(positions, str):
        positions = _parse_csv_or_json_list(positions)
    durations = args.pop("durations", None)
    if isinstance(durations, str):
        durations = _parse_csv_or_json_list(durations)
    pitches = args.pop("pitches", None)
    if isinstance(pitches, str):
        pitches = _parse_csv_or_json_list(pitches)
    chords = args.pop("chords", None)
    if isinstance(chords, str):
        chords = [str(c) for c in _parse_csv_or_json_list(chords)]
    ref_pos = args.pop("reference_position", args.pop("at", "1:1"))
    include_ruler = bool(args.pop("include_ruler", args.pop("ruler", False)))
    start_bar = int(args.pop("start_bar", 1))
    bar_count = int(args.pop("bar_count", 16))
    bpm = float(args.pop("bpm", 120.0))
    time_sig = str(args.pop("time_signature", "4/4"))
    ppq = int(args.pop("ppq", 480))
    if args:
        raise ValueError(f"unknown convert flag(s): {', '.join(sorted(args))}")
    print(
        musical_convert_impl(
            project_id=project_id,
            positions=positions,
            durations=durations,
            pitches=pitches,
            chords=chords,
            reference_position=ref_pos,
            include_ruler=include_ruler,
            start_bar=start_bar,
            bar_count=bar_count,
            bpm=bpm,
            time_signature=time_sig,
            ppq=ppq,
        )
    )


def _run_call_command(rest: list[str]) -> None:
    if not rest or rest[0] in {"-h", "--help"}:
        print(
            "Usage:\n"
            "  bdf-tool call <tool_name|domain.action> [--args '{...}' | --args-file FILE | --key value ...] [--select a,b] [--raw-units]\n"
            "  bdf-tool call --steps '[{...}]' [--select a,b] [--raw-units]\n\n"
            "Discover tools first with: bdf-tool help [--query KEYWORD]"
        )
        return
    tool_name = ""
    flag_tokens = rest
    if not rest[0].startswith("--"):
        tool_name = rest[0]
        flag_tokens = rest[1:]
        if any(t in {"-h", "--help"} for t in flag_tokens):
            print(bdf_help_impl(topic=tool_name))
            return
    args, select, human_units, steps = _parse_dynamic_flags(flag_tokens, tool_name=tool_name)
    out = asyncio.run(
        bdf_call_impl(
            tool=tool_name,
            args=(args if tool_name else None),
            steps=steps,
            select=select,
            human_units=human_units,
        )
    )
    print(out)


def _run_domain_command(domain_id: str, rest: list[str]) -> None:
    if not rest or rest[0] in {"-h", "--help"}:
        print(_format_domain_help(domain_id))
        return
    action = rest[0].strip().lower()
    flag_tokens = rest[1:]
    tool_name = resolve_tool_name(f"{domain_id}.{action}") or resolve_tool_name(
        f"{domain_id}.{action.replace('_', '-')}"
    )
    if not tool_name:
        catalog = get_catalog()
        valid_actions = sorted(e.action for e in catalog.values() if e.domain == domain_id)
        close = difflib.get_close_matches(action.replace("_", "-"), valid_actions, n=4, cutoff=0.35)
        raise GatewayError({
            "ok": False,
            "error": f"unknown action {action!r} in domain '{domain_id}'",
            "did_you_mean": close,
            "available_actions": valid_actions,
            "hint": f"Run 'bdf-tool {domain_id} --help' to list all actions in this domain.",
        })
    if any(t in {"-h", "--help"} for t in flag_tokens):
        print(bdf_help_impl(topic=tool_name))
        return
    args, select, human_units, steps = _parse_dynamic_flags(flag_tokens, tool_name=tool_name)
    if steps is not None:
        raise ValueError("use 'bdf-tool call --steps ...' for multi-step pipelines")
    out = asyncio.run(
        bdf_call_impl(
            tool=tool_name,
            args=args,
            select=select,
            human_units=human_units,
        )
    )
    print(out)


def maybe_run_grouped_cli(
    argv: list[str] | None,
    *,
    data_dir: Path,
    handle_empty: bool = True,
) -> bool:
    """Handle hierarchical progressive-disclosure CLI invocations; return False for legacy flat commands."""
    tokens = list(sys.argv[1:] if argv is None else argv)
    if not tokens:
        if not handle_empty:
            return False
        print(_format_top_help())
        return True
    if tokens[0] in {"-h", "--help"}:
        print(_format_top_help())
        return True

    first = tokens[0].strip().lower()
    domain_map = _domain_alias_map()
    if first not in {"help", "call", "convert"} and first not in domain_map:
        return False

    _sync_mcp_data_dir(data_dir)
    try:
        if first == "help":
            _run_help_command(tokens[1:])
        elif first == "convert":
            _run_convert_command(tokens[1:])
        elif first == "call":
            _run_call_command(tokens[1:])
        else:
            _run_domain_command(domain_map[first], tokens[1:])
        return True
    except GatewayError as exc:
        print(str(exc))
        raise SystemExit(2) from exc
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc), "type": type(exc).__name__}, ensure_ascii=False, indent=2))
        raise SystemExit(2) from exc
