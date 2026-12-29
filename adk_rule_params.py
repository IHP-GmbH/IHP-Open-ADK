# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 IHP GmbH
"""adk_rule_params -- the ADK assembly rule values and adapter overrides.

Reads ``config/rule_params.json`` and the numeric overrides an interposer or
interconnect adapter declares (``drc_rules['NAME'] = NUMBER``,
``interconnect_rules['NAME'] = NUMBER``). The deck evaluates an adapter as
Ruby, so the parsers read one literal form, above any other code, and refuse
every other line that names a rule table rather than skip it
(:class:`UnreadOverrideError`).

An interposer can state its own values in a file of the same form, which its
technology package names. Such a file is used whole in place of the ADK's
(:func:`interposers_own_rules`), and its adapter begins with a line that stops
every check started without it (:data:`GUARD_LINES`).

Standard library only, and it imports nothing from the ADK, so a consumer can
load it by file from a pinned ADK root
(``importlib.util.spec_from_file_location``) and run that tree's code without
putting the ADK on ``sys.path``. Adapter ids resolve through
``adk_registry.py``, which loads the same way; this module takes a path.
"""
from __future__ import annotations

import importlib.util
import json
import math
import re
from pathlib import Path
from types import ModuleType
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

__all__ = [
    "RULE_PARAMS_RELPATH",
    "GUARD_LINES",
    "NO_FILE_GIVEN",
    "AssemblyRulesError",
    "UnreadOverrideError",
    "check_assembly_rules",
    "has_guard_line",
    "interposers_own_rules",
    "load_rule_params",
    "parse_adapter_overrides",
    "parse_interconnect_overrides",
    "read_assembly_rules",
    "refuse_without_assembly_rules",
    "read_rule_table",
]

RULE_PARAMS_RELPATH = Path("config") / "rule_params.json"
RULE_PARAMS_SCHEMA = Path(__file__).resolve().parent / "config" / "schema" / "rule_params.schema.json"
RULES_READER = Path(__file__).resolve().parent / "vendor" / "technology_package_rules_file.py"

#: What an interposer with its own values says when a check was started without them.
NO_FILE_GIVEN = (
    "This kit states its own distances between dies, and this check was started without "
    "them. Give the kit's file with --assembly-rules. If this ADK does not know that "
    "option, use a newer ADK.")

#: The first line of code of such an interposer's adapter, as an adapter is to be given it.
#: The comment stops an ADK from before --assembly-rules where it reads the adapter without
#: running it: a line that names drc_rules and is no override is refused there.
GUARD_LINES = (
    f'raise "{NO_FILE_GIVEN}" unless defined?(kit_assembly_rules) && kit_assembly_rules'
    "  # Without that file the ADK's own drc_rules would hold.",
)

# Adapters carry the line for good, so it is known by what it does, whatever its message
# and the rest of its comment say.
_GUARD_RE = re.compile(
    r'raise "(?:[^"\\#]|\\.)*" unless defined\?\(kit_assembly_rules\) && kit_assembly_rules'
    r"\s+#.*\bdrc_rules\b.*", re.ASCII)


_TABLES = ("drc_rules", "interconnect_rules")


def _override_re(table: str) -> "re.Pattern[str]":
    # One line, `<table>['NAME'] = NUMBER`, with an optional trailing comment.
    # NAME follows the config schema (^[A-Z][A-Za-z0-9_]*$). NUMBER is an
    # ASCII decimal literal whose integer part has no leading zero, since Ruby
    # reads 0250 as octal 168 (0 and 0.5 are fine). Anything else on a line
    # naming a table (2.5e2, 1_000, a trailing `;`, a second statement,
    # store/merge!, a computed value) does not match and is refused, never
    # truncated to a partial number.
    # The key's quotes must match, and \s is ASCII whitespace only, as Ruby's.
    return re.compile(
        rf"^\s*{table}\[\s*(?P<q>['\"])(?P<name>[A-Z][A-Za-z0-9_]*)(?P=q)\s*\]\s*=\s*"
        r"(?P<value>-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?)\s*(?:#.*)?$",
        re.ASCII,
    )


_TABLE_PATTERNS = {table: _override_re(table) for table in _TABLES}

# A line led by one of these continues the previous expression in Ruby (`.`
# and `&.` always; `&&`, `||`, `and`, `or` in newer Ruby), so after a literal
# override it could change the value without naming the table. `and`/`or`
# bind looser than `=` and cannot; they are refused anyway, as cheap caution.
_CONTINUATION_RE = re.compile(r"^\s*(?:&?\.|&&|\|\||(?:and|or)\b)")

# Ruby's whitespace; Python's str.strip() also strips NBSP and similar.
_RUBY_SPACE = " \t\n\v\f\r"


class UnreadOverrideError(ValueError):
    """Adapter lines the parser cannot read, so the applied value is unknown.

    ``lines`` holds ``(line number, text)`` for each refused line and
    ``reasons`` the reason for each, in the same order; the message gives
    both.

    An override is read in one form only, a literal
    ``<table>['NAME'] = NUMBER`` alone on its line, optionally followed by a
    comment naming neither table, and above any other code: only blank
    lines, comment lines and other overrides come before it. Any other line
    that names a rule table is refused, comment lines and an override's
    trailing comment included. So no override the deck applies is missed,
    unless the table is reached without its name (an alias, metaprogramming
    such as a reopened ``Hash#[]``, a file the adapter loads); adapters are
    vetted code, selected by registry id only.

    With no code above an override, nothing in the file can turn it into
    text, a branch or part of a larger statement (``a,`` before it makes
    Ruby store nil), so a read override is the value Ruby stores. A name
    assigned twice and a line continuing the last override are refused, so
    it is also the value Ruby keeps. Once a line other than an override is
    seen, every override below it is refused, so one stray line can list
    several.

    All of this holds per file. The deck evals the interposer adapter, the
    interconnect adapter and its own parts as one source, so a construct
    left open at the end of one file (an unclosed ``=begin``) could hide the
    overrides of the next. No parser checks that across files; the only
    cross-file check is that :func:`parse_interconnect_overrides` refuses
    ``drc_rules`` lines in an interconnect adapter.
    """

    def __init__(self, path: Path, table: str,
                 refused: List[Tuple[int, str, str]]):
        self.path = path
        self.table = table
        self.lines = [(n, text) for n, text, _ in refused]
        self.reasons = [why for _, _, why in refused]
        shown = "".join(f"\n  line {n} ({why}): {text}" for n, text, why in refused)
        super().__init__(
            f"adapter {path}: the ADK reads {table} overrides only as one "
            f"literal `{table}['NAME'] = NUMBER` per name, above any other "
            f"code, so the value the deck applies is unknown on:{shown}"
        )


class AssemblyRulesError(ValueError):
    """An interposer's own assembly rules file, or the adapter given with it, cannot be
    used. The message is the whole explanation."""


def read_assembly_rules(path: Union[str, Path], *,
                        on_warn: Optional[Callable[[str], None]] = None) -> Dict[str, float]:
    """Return the rules an interposer states in the file at ``path``.

    The file has the form of config/rule_params.json and is used whole, so what is not
    known in it is refused, and so is a missing rule. ``ASM_g`` may be missing here; the
    check asks for it when the interposer has wire-bond pads.
    """
    reader = _rules_reader()
    try:
        return reader.read_rules(Path(path), _rules_schema(), pads=None, on_warn=on_warn).values
    except reader.RulesFileError as exc:
        raise AssemblyRulesError(str(exc)) from exc


def _rules_reader() -> ModuleType:
    """The reader every tool uses, a copy of chiplet-spec's (vendor/README.md). Loaded by its
    path and only when a file is read, so this module still loads alone from its own file."""
    spec = importlib.util.spec_from_file_location(RULES_READER.stem, RULES_READER)
    reader = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(reader)
        reader.read_rules, reader.RulesFileError
    except Exception as exc:  # what a damaged module raises when it is run is open
        raise _incomplete("reader of assembly rules files", RULES_READER, "loaded",
                          getattr(exc, "strerror", None) or exc) from exc
    return reader


def _rules_schema() -> Dict[str, Any]:
    """The schema of the file, which holds the names of the rules."""
    try:
        schema = json.loads(RULE_PARAMS_SCHEMA.read_text(encoding="utf-8"))
        schema["properties"]["rules"]["properties"]
    except (OSError, ValueError, LookupError, TypeError) as exc:
        reason = getattr(exc, "strerror", None) or (
            exc if isinstance(exc, ValueError) else "it holds no list of rules")
        raise _incomplete("list of the assembly rules", RULE_PARAMS_SCHEMA, "read",
                          reason) from exc
    return schema


def _incomplete(what: str, file: Path, verb: str, reason: object) -> AssemblyRulesError:
    """The refusal when a file of the ADK itself is missing or broken."""
    return AssemblyRulesError(
        f"The ADK's {what}, {file}, cannot be {verb}: {reason}. This copy of the ADK is "
        "incomplete or damaged. Nothing was run. Install the ADK again.")


def _adapter_lines(path: Union[str, Path]) -> List[str]:
    """The lines of an adapter, stripped, so a file with Windows line ends reads the same.
    A comment in another encoding does not stop the reading."""
    with Path(path).open(encoding="utf-8", errors="replace", newline="") as f:
        return [line.strip(_RUBY_SPACE) for line in f.read().split("\n")]


def has_guard_line(adapter_path: Union[str, Path]) -> bool:
    """Whether the first line of code of an interposer adapter is the one that stops a
    check started without the interposer's own values."""
    code = (line for line in _adapter_lines(adapter_path) if line and not line.startswith("#"))
    first, second = next(code, ""), next(code, "")
    return bool(_GUARD_RE.fullmatch(first)) and not _CONTINUATION_RE.match(second)


def refuse_without_assembly_rules(interposer_adapter: Union[str, Path]) -> None:
    """Refuse the adapter of an interposer with its own values when no file of them was
    given. The adapter's line says the same to a deck that is started in another way."""
    if has_guard_line(interposer_adapter):
        raise AssemblyRulesError(NO_FILE_GIVEN)


def check_assembly_rules(path: Union[str, Path],
                         interposer_adapter: Optional[Union[str, Path]] = None,
                         interconnect_adapter: Optional[Union[str, Path]] = None, *,
                         on_warn: Optional[Callable[[str], None]] = None) -> Dict[str, float]:
    """Return the rules an interposer states in the file at ``path``, once the adapters used
    with it are held to it: the interposer adapter begins with the guard line, and neither
    adapter names the table of rule values, whose entries would replace those of the file. A
    comment counts too, as in :func:`parse_adapter_overrides`."""
    rules = read_assembly_rules(path, on_warn=on_warn)
    if interposer_adapter is not None and not has_guard_line(interposer_adapter):
        raise AssemblyRulesError(
            f"The interposer adapter {interposer_adapter} does not start with the line that "
            f"belongs to a kit with its own distances, so {path} was not used and nothing was "
            "checked. If this is the kit's own adapter, make this its first line of code: "
            f"{GUARD_LINES[0]}\nIf the file belongs to another kit, give that kit's adapter.")
    for kind, adapter in (("interposer", interposer_adapter),
                          ("interconnect", interconnect_adapter)):
        for number, line in enumerate(_adapter_lines(adapter) if adapter else (), 1):
            if re.search(r"\bdrc_rules\b", line) and not _GUARD_RE.fullmatch(line):
                raise AssemblyRulesError(
                    f"The {kind} adapter {adapter} names drc_rules in line {number}, and the "
                    f"interposer states its own values in {path}. A line of an adapter would "
                    "replace one of them, so nothing was checked. Take the line out, and set the "
                    "value in the file.")
    return rules


def interposers_own_rules(path: Optional[Union[str, Path]],
                          interposer_adapter: Optional[Union[str, Path]],
                          interconnect_adapter: Optional[Union[str, Path]] = None, *,
                          on_warn: Optional[Callable[[str], None]] = None,
                          ) -> Optional[Dict[str, float]]:
    """Whose values a check goes by: the rules of the interposer's file at ``path``, held to
    both adapters (:func:`check_assembly_rules`), or None when no file is given and the ADK's
    values hold, with the adapters' own over them. An adapter that needs a file and has none
    is refused."""
    if path is not None:
        return check_assembly_rules(path, interposer_adapter, interconnect_adapter,
                                    on_warn=on_warn)
    if interposer_adapter is not None:
        refuse_without_assembly_rules(interposer_adapter)
    return None


def read_rule_table(path: Union[str, Path]) -> Dict[str, float]:
    """Return the ``rules`` table of a rule_params.json file."""
    source = Path(path)
    data = json.loads(source.read_text())
    if "rules" not in data:
        raise ValueError(f"{source}: missing required 'rules' key.")
    rules = {name: float(value) for name, value in data["rules"].items()}
    # json.loads accepts NaN, Infinity and 1e999 (inf): no rule value.
    bad = sorted(name for name, value in rules.items() if not math.isfinite(value))
    if bad:
        raise ValueError(f"{source}: rules that are not finite: {', '.join(bad)}.")
    return rules


def load_rule_params(adk_root: Union[str, Path]) -> Dict[str, float]:
    """Return the ``rules`` table of ``<adk_root>/config/rule_params.json``."""
    return read_rule_table(Path(adk_root) / RULE_PARAMS_RELPATH)


def _parse_overrides(adapter_path: Path, table: str) -> Dict[str, float]:
    """Return the ``<table>['NAME'] = NUMBER`` overrides of a .drc adapter.

    Raises :class:`UnreadOverrideError` on the lines it lists. Lines split on
    newlines only, as Ruby's do: the file is read without newline
    translation, so a lone ``\r`` stays inside its line.
    """
    pattern = _TABLE_PATTERNS[table]
    overrides: Dict[str, float] = {}
    refused: List[Tuple[int, str, str]] = []
    below_code = prev_is_override = False
    with adapter_path.open(encoding="utf-8", newline="") as f:
        text = f.read()
    for number, line in enumerate(text.split("\n"), 1):
        stripped = line.strip(_RUBY_SPACE)
        if not stripped:
            continue
        comment = stripped.startswith("#")
        m = None if comment else pattern.match(line)
        rest = line[m.end("value"):] if m else line
        if _GUARD_RE.fullmatch(stripped):
            why = None  # it sets nothing, and its comment is what the line has to say
        elif any(t in rest for t in _TABLES):
            why = ("comment names a rule table" if comment or m
                   else f"not a literal {table} override")
        elif m and below_code:
            why = "below other code"
        elif m and m.group("name") in overrides:
            why = "assigned twice"
        elif prev_is_override and _CONTINUATION_RE.match(line):
            why = "continues an override"
        else:
            why = None
        if why:
            refused.append((number, stripped, why))
        elif m:
            # -0 and -0.0 read as 0; Ruby keeps -0.0, equal in value.
            overrides[m.group("name")] = float(m.group("value")) + 0.0
        if not comment:
            prev_is_override = m is not None
            below_code = below_code or m is None
    if refused:
        raise UnreadOverrideError(adapter_path, table, refused)
    return overrides


def parse_adapter_overrides(adapter_path: Union[str, Path]) -> Dict[str, float]:
    """Return the drc_rules[] overrides of a .drc interposer adapter."""
    return _parse_overrides(Path(adapter_path), "drc_rules")


def parse_interconnect_overrides(adapter_path: Union[str, Path]) -> Dict[str, float]:
    """Return the interconnect_rules[] overrides of an interconnect adapter."""
    return _parse_overrides(Path(adapter_path), "interconnect_rules")
