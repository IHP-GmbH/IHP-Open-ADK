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
(:func:`check_assembly_rules`), and its adapter begins with a line that stops
every check started without it (:data:`GUARD_LINES`).

Standard library only, and it imports nothing from the ADK, so a consumer can
load it by file from a pinned ADK root
(``importlib.util.spec_from_file_location``) and run that tree's code without
putting the ADK on ``sys.path``. Adapter ids resolve through
``adk_registry.py``, which loads the same way; this module takes a path.
"""
from __future__ import annotations

import json
import math
import re
import sys
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple, Union

__all__ = [
    "RULE_PARAMS_RELPATH",
    "SUPPORTED_ASSEMBLY_RULES_VERSION",
    "GUARD_LINES",
    "NO_FILE_GIVEN",
    "AssemblyRulesError",
    "UnreadOverrideError",
    "check_assembly_rules",
    "has_guard_line",
    "load_rule_params",
    "parse_adapter_overrides",
    "parse_interconnect_overrides",
    "read_assembly_rules",
    "refuse_without_assembly_rules",
    "read_rule_table",
]

RULE_PARAMS_RELPATH = Path("config") / "rule_params.json"
RULE_PARAMS_SCHEMA = Path(__file__).resolve().parent / "config" / "schema" / "rule_params.schema.json"

#: The form of an interposer's own assembly rules file this ADK reads. It is not the
#: ADK's release, nor the number of config/rule_params.json.
SUPPORTED_ASSEMBLY_RULES_VERSION = "0.3"

#: What an interposer with its own values says when a check was started without them.
NO_FILE_GIVEN = (
    "This kit states its own distances between dies, and this check was started without "
    "them. Give the kit's file with --assembly-rules. If this ADK does not know that "
    "option, use a newer ADK.")

#: The first line of code of such an interposer's adapter, in every form this ADK has
#: published, the present one first. A form is never taken out: adapters carry it.
GUARD_LINES = (
    f'raise "{NO_FILE_GIVEN}" unless defined?(kit_assembly_rules) && kit_assembly_rules',
)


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
    known in it is refused, and so is a missing rule. The names come from the schema.
    ``ASM_g`` may be missing here; the check asks for it when the interposer has
    wire-bond pads.
    """
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"),
                          object_pairs_hook=lambda pairs: _once(path, pairs))
    except AssemblyRulesError:  # a ValueError too, with its own words
        raise
    except (OSError, ValueError) as exc:
        reason = getattr(exc, "strerror", None) or exc
        raise AssemblyRulesError(
            f"The assembly rules file {path} cannot be read: {reason}. No other values were "
            "used in its place. Check the path given to --assembly-rules.") from exc
    if not isinstance(data, dict):
        raise AssemblyRulesError(f"{path} is not a JSON object.")
    schema = json.loads(RULE_PARAMS_SCHEMA.read_text(encoding="utf-8"))
    table = schema["properties"]["rules"]
    _check_form(path, data.get("version"), on_warn)
    for key in sorted(set(data) - set(schema["properties"])):
        raise AssemblyRulesError(
            f"{path} has the key {key}, which this tool does not know. Nothing was run. The "
            f"file may have {_listed(schema['properties'])}.")
    rules, described = data.get("rules"), data.get("rule_descriptions", {})
    if not isinstance(rules, dict):
        raise AssemblyRulesError(f"{path} has no object rules.")
    if not isinstance(described, dict):
        raise AssemblyRulesError(f"{path} has rule_descriptions that are not an object.")
    for name in sorted((set(rules) | set(described)) - set(table["properties"])):
        raise AssemblyRulesError(
            f"{path} states the rule {name}, which this tool does not know, so it could not be "
            f"checked. Nothing was run. It knows {_listed(table['properties'])}. Correct the "
            "name, or use a newer version of the tool.")
    for name, value in sorted(rules.items()):
        # NaN compares false with every number, and true is an int to Python.
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not (
                0 < value <= sys.float_info.max):
            raise AssemblyRulesError(
                f"{path} states {name} as {json.dumps(value)}. It must be a number larger than 0.")
    for name in table["required"]:
        if name not in rules:
            raise AssemblyRulesError(
                f"{path} does not state {name}. An interposer's own file is used whole, and no "
                f"value is taken from the ADK in its place. Add {name}.")
    texts = {"description": data.get("description", ""),
             **{f"rule_descriptions/{name}": text for name, text in described.items()}}
    for where, text in texts.items():
        if not isinstance(text, str):
            raise AssemblyRulesError(f"{path}: {where} is {json.dumps(text)}. It must be a text.")
    return {name: float(value) for name, value in rules.items()}


def _once(path: Union[str, Path], pairs) -> Dict[str, object]:
    """One JSON object, refused when it states a name twice: ``json`` keeps the last value
    and does not say so."""
    stated: Dict[str, object] = {}
    for name, value in pairs:
        if name in stated:
            raise AssemblyRulesError(
                f"{path} states {name} twice. Nothing was run. Keep the one that holds.")
        stated[name] = value
    return stated


def _listed(names) -> str:
    *most, last = names
    return f"{', '.join(most)} and {last}"


def _check_form(path, version, on_warn: Optional[Callable[[str], None]]) -> None:
    """Refuse another major of the file's form; say it when the minor is higher."""
    known = SUPPORTED_ASSEMBLY_RULES_VERSION
    if not isinstance(version, str) or not re.fullmatch(r"[0-9]+\.[0-9]+(\.[0-9]+)?", version):
        raise AssemblyRulesError(
            f'{path}: version {json.dumps(version)} is not a version. Write it as "MAJOR.MINOR"; '
            f'the present form is "{known}".')
    stated, own = ([int(part) for part in text.split(".")[:2]] for text in (version, known))
    if stated[0] != own[0]:
        what = "Use a newer ADK." if stated > own else f"Bring the file to the form {known}."
        raise AssemblyRulesError(
            f"{path} has version {version}, and this ADK reads the form {known}. {what}")
    if stated > own and on_warn is not None:
        on_warn(f"{path}: version {version!r} is newer than the supported {known!r} (same major "
                f"{own[0]}); reading it as {known!r}; anything in it that this version does not "
                "know is refused")


def _adapter_lines(path: Union[str, Path]) -> List[str]:
    """The lines of an adapter, stripped, so a file with Windows line ends reads the same.
    A comment in another encoding does not stop the reading."""
    with Path(path).open(encoding="utf-8", errors="replace", newline="") as f:
        return [line.strip(_RUBY_SPACE) for line in f.read().split("\n")]


def has_guard_line(adapter_path: Union[str, Path]) -> bool:
    """Whether the first line of code of an interposer adapter is the one that stops a
    check started without the interposer's own values."""
    code = (line for line in _adapter_lines(adapter_path) if line and not line.startswith("#"))
    return next(code, None) in GUARD_LINES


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
            if re.search(r"\bdrc_rules\b", line):
                raise AssemblyRulesError(
                    f"The {kind} adapter {adapter} names drc_rules in line {number}, and the "
                    f"interposer states its own values in {path}. A line of an adapter would "
                    "replace one of them, so nothing was checked. Take the line out, and set the "
                    "value in the file.")
    return rules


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
        if any(t in rest for t in _TABLES):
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
