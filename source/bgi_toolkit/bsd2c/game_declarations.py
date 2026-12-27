"""Read BGI declarations without evaluating source code or preprocessor directives."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path
import re

from .definitions import parse_signature_prototype
from .signatures import Signature


@dataclass
class GameDeclarations:
    system: dict[str, Signature] = field(default_factory=dict)
    scripts: dict[str, dict[str, Signature]] = field(default_factory=dict)


_COMMENTS = re.compile(r'"(?:\\.|[^"\\])*"|//[^\n]*|/\*.*?\*/', re.DOTALL)
_DECL = re.compile(
    r'^\s*@(?:(?:SystemCall|DisplayFunction)\s+(0x[\da-f]+)|Function)\s+'
    r'([^;{}]+?\([^;{}]*\))\s*;', re.MULTILINE | re.IGNORECASE,
)
_DEFINITION = re.compile(r'^\s*(\w+\**\s+\w+\s*\([^(){};]*\))\s*\{', re.MULTILINE)


def _text(path: Path) -> str:
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp932", errors="replace")
    return _COMMENTS.sub(lambda m: m[0] if m[0].startswith('"') else ' ', text)


def _prototype(text: str, opcode: str | None = None) -> Signature | None:
    text = " ".join(text.split())
    try:
        return parse_signature_prototype(text, "game", (opcode,) if opcode else ())
    except ValueError:
        # Unexpanded macros and non-prototype declarations are not reliable hints.
        return None


def load_game_declarations(directory: Path) -> GameDeclarations:
    """Look next to the input directory, never in unrelated parent projects."""
    result = GameDeclarations()
    for folder in (directory, directory.parent / "Script", directory / "Script"):
        if (folder / "Include" / "BSS.h").is_file() or (folder / "BSS.h").is_file():
            break
    else:
        return result

    for path in sorted(folder.rglob("*.h")):
        text = _text(path)
        library = re.search(r'^\s*@Library\s+"([^"]+)"', text, re.MULTILINE)
        key = (library[1] if library else path.stem).lower().removesuffix("._bs")
        for match in _DECL.finditer(text):
            opcode = f"f_{int(match[1], 16):03x}" if match[1] else None
            signature = _prototype(match[2], opcode)
            if signature is None:
                continue
            if opcode:
                result.system[opcode] = signature
            else:
                result.scripts.setdefault(key, {})[signature.name] = signature

    # Private functions often have no public prototype. Only read declarations.
    for path in sorted(folder.rglob("*.bsc")):
        local = result.scripts.setdefault(path.stem.lower(), {})
        for match in _DEFINITION.finditer(_text(path)):
            signature = _prototype(match[1])
            if signature is None:
                continue
            public = local.get(signature.name)
            if public and signature.arg_count == public.arg_count:
                params = tuple(replace(p, default=q.default) for p, q in zip(signature.params, public.params))
                signature = replace(signature, params=params)
            local[signature.name] = signature
    return result
