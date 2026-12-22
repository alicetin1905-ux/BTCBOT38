"""Checks JSON against the TypeScript types of the dashboard, so that both sides agree.

It knows only the small part of the language that ``frontend/src/types.ts`` uses.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

FILE = Path(__file__).resolve().parents[1] / "frontend" / "src" / "types.ts"
_TOKEN = re.compile(r'"[^"]*"|\w+|[{}\[\]()<>|&;:,?=]')
#: A type is a tuple: its kind and what belongs to it.
Type = tuple[Any, ...]


class Types:
    def __init__(self, text: str) -> None:
        self._t: list[str] = _TOKEN.findall(re.sub(r"//.*|/\*.*?\*/", "", text))
        self._i = 0
        self.named: dict[str, tuple[list[str], Type]] = {}
        while self._i < len(self._t):
            self._statement()

    # ------------------------------------------------------------- reading
    def _next(self, expected: str | None = None) -> str:
        token = self._t[self._i]
        assert expected in (None, token), f"{expected!r} expected at {self._t[self._i - 5 :][:10]}"
        self._i += 1
        return token

    def _is(self, token: str) -> bool:
        return self._i < len(self._t) and self._t[self._i] == token

    def _take(self, token: str) -> bool:
        found = self._is(token)
        self._i += found
        return found

    def _statement(self) -> None:
        self._take("export")
        kind, name = self._next(), self._next()
        args = []
        if self._take("<"):
            args.append(self._next())
            self._next(">")
        if kind == "type":
            self._next("=")
        self.named[name] = (args, self._type())
        self._take(";")

    def _type(self) -> Type:
        self._take("|")
        parts = [self._both()]
        while self._take("|"):
            parts.append(self._both())
        return parts[0] if len(parts) == 1 else ("any", parts)

    def _both(self) -> Type:
        parts = [self._list()]
        while self._take("&"):
            parts.append(self._list())
        return parts[0] if len(parts) == 1 else ("all", parts)

    def _list(self) -> Type:
        t = self._one()
        while self._take("["):
            self._next("]")
            t = ("list", t)
        return t

    def _one(self) -> Type:
        if self._take("("):
            t = self._type()
            self._next(")")
            return t
        if self._take("{"):
            fields: dict[str, tuple[bool, Type]] = {}
            while not self._take("}"):
                name = self._next()
                optional = self._take("?")
                self._next(":")
                fields[name] = (optional, self._type())
                self._take(";")
            return ("object", fields)
        name, args = self._next(), []
        if self._take("<"):
            args.append(self._type())
            while self._take(","):
                args.append(self._type())
            self._next(">")
        return ("name", name, args)

    # ------------------------------------------------------------ checking
    def errors(self, name: str, value: Any) -> list[str]:
        return self._check(("name", name, []), value, name, {})

    def _check(self, t: Type, v: Any, at: str, env: Mapping[str, Type]) -> list[str]:
        kind = t[0]
        if kind == "any":
            found = [self._check(p, v, at, env) for p in t[1]]
            return [] if [] in found else max(found, key=lambda e: len(e[0]))
        if kind == "all":
            return [e for p in t[1] for e in self._check(p, v, at, env)]
        if kind == "list":
            if not isinstance(v, list):
                return [f"{at}: a list expected, found {v!r:.60}"]
            return [e for i, x in enumerate(v) for e in self._check(t[1], x, f"{at}[{i}]", env)]
        if kind == "object":
            if not isinstance(v, dict):
                return [f"{at}: an object expected, found {v!r:.60}"]
            out = []
            for k, (optional, inner) in t[1].items():
                if k in v:
                    out += self._check(inner, v[k], f"{at}.{k}", env)
                elif not optional:
                    out.append(f"{at}.{k} is missing")
            return out
        return self._named(t[1], t[2], v, at, env)

    def _named(
        self, name: str, args: list[Type], v: Any, at: str, env: Mapping[str, Type]
    ) -> list[str]:
        plain: dict[str, bool] = {
            "string": isinstance(v, str),
            "boolean": isinstance(v, bool),
            "number": isinstance(v, int | float) and not isinstance(v, bool),
            "null": v is None,
        }
        if name in plain:
            return [] if plain[name] else [f"{at}: {name} expected, found {v!r:.60}"]
        if name in env:
            return self._check(env[name], v, at, {})
        if name == "Record":
            if not isinstance(v, dict):
                return [f"{at}: an object expected, found {v!r:.60}"]
            return [e for k, x in v.items() for e in self._check(args[1], x, f"{at}.{k}", env)]
        names, body = self.named[name]
        bound = {n: a if a[0] != "name" or a[1] not in env else env[a[1]]
                 for n, a in zip(names, args, strict=True)}  # fmt: skip
        return self._check(body, v, at, bound)


def load() -> Types:
    return Types(FILE.read_text(encoding="utf-8"))
