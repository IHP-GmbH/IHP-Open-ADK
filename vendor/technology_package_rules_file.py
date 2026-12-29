# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 IHP GmbH
"""The one reader of an assembly rules file: the ADK's form of ``rule_params.json``, as an
interposer's package states it.

A tool may carry this file alone and load it by its path, so it uses the standard library
only and imports nothing of this package. It raises :class:`RulesFileError`, which each tool
turns into its own refusal with the same words. The names it knows are those of the
``schema`` it is given (``schemas/rule_params.schema.json``).
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, NamedTuple, NoReturn, Optional, Set, Tuple

#: The form of an assembly rules file this reader reads. Not the ADK's release.
SUPPORTED_ASSEMBLY_RULES_VERSION = "0.3"

#: The rule that only an interposer with wire-bond pads has to state.
_PAD_RULE = "ASM_g"

_VERSION = re.compile(r"([0-9]+)\.([0-9]+)(\.[0-9]+)?")


class RulesFileError(ValueError):
    """The file cannot be used. The message is the whole explanation and names the file."""


class RulesFile(NamedTuple):
    """What the file states: the bytes read, the version of its form and each rule's value."""

    raw: bytes
    version: str
    values: Dict[str, float]


def loads_once(text: str) -> Tuple[Any, List[str]]:
    """The JSON document ``text``, and the names that an object of it states twice: ``json``
    keeps the last value of such a name and does not say so."""
    repeated: List[str] = []

    def one(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
        seen: Set[str] = set()
        for name, _ in pairs:
            if name in seen:
                repeated.append(name)
            seen.add(name)
        return dict(pairs)

    return json.loads(text, object_pairs_hook=one), repeated


def stated_twice(path: Path, name: str) -> str:
    """The words for a ``name`` of :func:`loads_once` in the file at ``path``."""
    return f"{path} states {name} twice. Nothing was run. Keep the one that holds."


def read_rules(path: Path, schema: Dict[str, Any], *, pads: Optional[bool],
               on_warn: Optional[Callable[[str], None]] = None) -> RulesFile:
    """The rules in the file at ``path``, which is used whole: a rule it leaves out is never
    taken from the ADK, and what this reader does not know in it is refused, since a rule
    that nobody checks is worse than a run that does not start.

    ``pads`` says whether the interposer has wire-bond pads; None when the caller does not
    know yet, who then has to ask for the pads' rule itself once it knows. ``on_warn`` is
    given the words for a file of a later minor form, and for a rule the file may leave out
    and does."""
    try:
        raw = Path(path).read_bytes()
        data, repeated = loads_once(raw.decode("utf-8"))
    except (OSError, ValueError, RecursionError) as exc:
        _refuse(f"The assembly rules file {path} cannot be read: "
                f"{getattr(exc, 'strerror', None) or exc}. No other values were used in its "
                "place. Check the file and its path.")
    if repeated:
        _refuse(stated_twice(path, repeated[0]))
    if not isinstance(data, dict):
        _refuse(f"{path} is not a JSON object.")
    version = _form(path, data.get("version"), on_warn)
    keys = schema["properties"]
    known = keys["rules"]["properties"]
    needed = {*keys["rules"]["required"], *((_PAD_RULE,) if pads else ())}
    for key in sorted(set(data) - set(keys)):
        _refuse(f"{path} has the key {key}, which this tool does not know. Nothing was run. "
                f"The file may have {_listed(keys)}.")
    rules, described = data.get("rules"), data.get("rule_descriptions", {})
    if not isinstance(rules, dict):
        _refuse(f"{path} has no object rules.")
    if not isinstance(described, dict):
        _refuse(f"{path} has rule_descriptions that are not an object.")
    for name in sorted((set(rules) | set(described)) - set(known)):
        _refuse(f"{path} states the rule {name}, which this tool does not know, so it could "
                f"not be checked. Nothing was run. It knows {_listed(known)}. Correct the "
                "name, or use a newer version of the tool.")
    for name, value in sorted(rules.items()):
        # NaN compares false with every number, and true is an int to Python.
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not (
                0 < value <= sys.float_info.max):
            _refuse(f"{path} states {name} as {json.dumps(value)}. It must be a finite "
                    "number larger than 0.")
    for name in known:
        if name in needed and name not in rules:
            _refuse(f"{path} does not state {name}. An interposer's own file is used whole, and "
                    f"no value is taken from the ADK in its place. Add {name}.")
        if name not in rules and name != _PAD_RULE and on_warn is not None:
            on_warn(f"{path} does not state {name}, so {name} is not checked.")
    texts = {"description": data.get("description", ""),
             **{f"rule_descriptions/{name}": text for name, text in described.items()}}
    for where, text in texts.items():
        if not isinstance(text, str):
            _refuse(f"{path}: {where} is {json.dumps(text)}. It must be a text.")
    return RulesFile(raw, version, {name: float(rules[name]) for name in known if name in rules})


def _form(path: Path, version: Any, on_warn: Optional[Callable[[str], None]]) -> str:
    """The version of the file's form as "MAJOR.MINOR". A later minor is read, and said."""
    known = SUPPORTED_ASSEMBLY_RULES_VERSION
    if version is None:
        _refuse(f'{path} states no version. Write it as "MAJOR.MINOR"; the present form is '
                f'"{known}".')
    parsed = _VERSION.fullmatch(version) if isinstance(version, str) else None
    if parsed is None:
        _refuse(f"{path}: version {json.dumps(version)} is not a version. Write it as "
                f'"MAJOR.MINOR"; the present form is "{known}".')
    major, minor = int(parsed[1]), int(parsed[2])
    form, own = f"{major}.{minor}", tuple(map(int, known.split(".")))
    if major != own[0]:
        _refuse(f"{path} has the form {form}, and this tool reads {known}. Use a version of the "
                f"tool that reads {form}, or bring the file to {known}.")
    if minor > own[1] and on_warn is not None:
        on_warn(f"{path} has the form {form}, which is later than the {known} this tool reads. "
                f"It is read as {known}, and anything in it that {known} does not have is "
                "refused.")
    return form


def _refuse(text: str) -> NoReturn:
    raise RulesFileError(text)


def _listed(names) -> str:
    *most, last = names
    return f"{', '.join(most)} and {last}"
