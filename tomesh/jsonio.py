"""Small JSONC reader for TaCZ's Gson-style comments; never evaluates input."""
from __future__ import annotations
import hashlib
import json
import math
from pathlib import Path


class ConversionError(ValueError):
    pass


def loads(data: bytes | str, *, allow_duplicate_keys: bool = False, on_duplicate=None):
    text = data.decode('utf-8-sig') if isinstance(data, bytes) else data.lstrip('\ufeff')
    # Strip comments only outside quoted strings and preserve line numbers.
    out, i, quoted, escaped = [], 0, False, False
    while i < len(text):
        c = text[i]
        if quoted:
            out.append(c)
            if escaped:
                escaped = False
            elif c == '\\':
                escaped = True
            elif c == '"':
                quoted = False
            i += 1
        elif c == '"':
            quoted = True
            out.append(c)
            i += 1
        elif text[i:i+2] == '//':
            end = text.find('\n', i)
            end = len(text) if end < 0 else end
            out.extend(' ' for _ in range(end-i))
            i = end
        elif text[i:i+2] == '/*':
            end = text.find('*/', i+2)
            if end < 0:
                raise ConversionError('Unterminated JSON block comment')
            out.extend('\n' if ch == '\n' else ' ' for ch in text[i:end+2])
            i = end+2
        else:
            out.append(c)
            i += 1
    # Permit trailing commas, also only outside strings.
    text = ''.join(out)
    out, i, quoted, escaped = [], 0, False, False
    while i < len(text):
        c = text[i]
        if quoted:
            if escaped:
                escaped = False
            elif c == '\\':
                escaped = True
            elif c == '"':
                quoted = False
        elif c == '"':
            quoted = True
        elif c == ',':
            j = i+1
            while j < len(text) and text[j].isspace():
                j += 1
            if j < len(text) and text[j] in ']}':
                c = ' '
        out.append(c)
        i += 1
    def unique_pairs(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                if not allow_duplicate_keys:
                    raise ConversionError(f'Duplicate JSON key: {key}')
                if on_duplicate is not None:
                    on_duplicate(key)
            result[key] = value
        return result
    try:
        return json.loads(''.join(out), object_pairs_hook=unique_pairs,
                          parse_constant=lambda x: (_ for _ in ()).throw(ConversionError(f'Nonfinite JSON number {x}')))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ConversionError(str(exc)) from exc


def dumps(value, *, pretty=False) -> bytes:
    return (json.dumps(value, ensure_ascii=False, allow_nan=False,
                       indent=2 if pretty else None,
                       separators=None if pretty else (',', ':')) + '\n').encode('utf-8')


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def write_json(path: Path, value, *, pretty=True):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(dumps(value, pretty=pretty))


def number(value, where='number') -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ConversionError(f'{where}: expected a finite number')
    return float(value)


def vector(value, dim=3, where='vector') -> list[float]:
    if not isinstance(value, list) or len(value) != dim:
        raise ConversionError(f'{where}: expected {dim} numbers')
    return [number(x, where) for x in value]
