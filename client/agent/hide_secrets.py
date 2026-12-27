"""hide(text): passwords, tokens, keys and webhook links in a game's own files never leave the player's PC.

The same file is in client/agent/ and server/ (the server ships without client/, and hides again for apps already
out). eval/auto_checks.py fails when the two differ: edit one, copy it over the other.

Two ways in, because neither is enough alone (audit, 2026-12-27: `botToken = "..."`, `"apiKey": "..."` and a Discord
webhook all left in full):
- by NAME: the value of any setting whose name holds one of `_WORD`, quoted or not, in JSON, TOML, YAML, .properties
  or Forge's .cfg, also when the value was cut before its closing quote;
- by SHAPE: a value that looks like a known kind of key, whatever it is called.
true / false / null stay: "useToken: true" says nothing secret. Every repeat is bounded: a file is untrusted text.
"""
from __future__ import annotations

import re

HIDDEN = "<oculto>"

_WORD = (r"(?:token|passw(?:or)?d|passphrase|senha|secret|credential|webhook|authorization|session[ _-]?id"
         r"|(?:api|private|access|auth|secret|encryption|signing|licen[cs]e)[ _-]?key"
         r"|(?-i:[a-z]Pass|[a-z]Pwd|(?<![A-Za-z])(?:pass|pwd|PASS|PWD))(?![A-Za-z]))")
_PLAIN = r"(?!(?:true|false|null|none)\b|<oculto>)"
_QUOTED = (r'(?:"""[\s\S]{0,4000}?(?:"""|\Z)' r"|'''[\s\S]{0,4000}?(?:'''|\Z)"
           r'|"(?:\\.|[^"\\\r\n])*"?' r"|'(?:\\.|[^'\\\r\n])*'?)")
_LIST = r"\[[^\]]{0,4000}\]?"
# Whole names only where the pattern is anchored (a line's start, "<", "?"); elsewhere the match starts at the word
# itself and what comes before it is simply left alone: a name's start tried at every letter made 200 KB take 11 s.
_NAME = r"[\w.-]{0,40}" + _WORD + r"[\w.-]{0,40}"
_LINE_KEY = (r"(?:\"[^\"\r\n]{0,60}" + _WORD + r"[^\"\r\n]{0,60}\"|'[^'\r\n]{0,60}" + _WORD + r"[^'\r\n]{0,60}'|"
             + _NAME + ")")
_KEY = _WORD + r"(?:[^\"'\r\n:=]{0,60}[\"']|[\w.-]{0,40})"

_BY_SHAPE = (
    re.compile(r"\beyJ[\w-]{8,}(?:\.[\w-]*){0,4}"),                                        # a JWT, whole or cut
    re.compile(r"(?i)\bhttps?://[\w.-]{0,60}discord(?:app)?\.com/api/(?:v\d+/)?webhooks/[^\s\"'<>]+"),
    re.compile(r"(?i)\bhttps?://hooks\.slack\.com/[^\s\"'<>]+"),
    re.compile(r"\b[\w-]{23,30}\.[\w-]{6,7}\.[\w-]{27,}"),                                 # a Discord bot's token
    re.compile(r"\b\d{8,10}:[\w-]{35}\b"),                                                 # a Telegram bot's
    re.compile(r"\b(?:gh[pousr]_|github_pat_|glpat-|xox[abprs]-|sk-|sk_|pk_live_|AIza|AKIA)[\w-]{16,}"),
)
_BY_NAME = (
    # Authorization: Bearer abc
    (re.compile(r"(?i)\b(Bearer|Basic)[ \t]+(?!<oculto>)[\w.+/=~-]{8,}"), r"\1 " + HIDDEN),
    # https://user:password@host, and ?token=abc in an address
    (re.compile(r"(?i)\b([a-z][a-z0-9+.-]{1,20}://)[^/\s:@\"']{0,200}:[^/\s@\"']{1,200}@"), r"\1" + HIDDEN + "@"),
    (re.compile(r"(?i)([?&](?:key|sig|signature|[\w-]{0,40}" + _WORD + r")=)(?!<oculto>)[^&\s\"'<>]+"), r"\1" + HIDDEN),
    # <password>abc</password>
    (re.compile(r"(?i)(<" + _NAME + r">)(?!<oculto>)[^<\r\n]+"), r"\1" + HIDDEN),
    # a YAML list under its name
    (re.compile(r"(?im)^([ \t]{0,60}" + _LINE_KEY + r"[ \t]*:[ \t]*\r?\n)(?:[ \t]*-[ \t]+[^\r\n]*(?:\r?\n|\Z)){1,200}"),
     r"\1" + HIDDEN + "\n"),
    # name = "value", 'value', """value""", ["a", "b"], and JSON with the value on the next line
    (re.compile(r"(?i)(" + _KEY + r"[ \t]*[:=]\s*)(?:" + _QUOTED + "|" + _LIST + ")"), r'\1"' + HIDDEN + '"'),
    # Forge's .cfg list: S:tokens <  (one per line)  >
    (re.compile(r"(?i)(" + _KEY + r"[ \t]*)<[ \t]*\r?\n[^>]{0,4000}>?"), r'\1"' + HIDDEN + '"'),
    # name=value on a line of its own (.properties, YAML, .cfg): all of it, a password may hold spaces and commas
    (re.compile(r"(?im)^([ \t#;/-]{0,60}(?:[A-Z]:)?" + _LINE_KEY + r"[ \t]*[:=][ \t]*)" + _PLAIN + r"(?=[^\s\"'\[{])[^\r\n]+"),
     r"\1" + HIDDEN),
    # the same in the middle of a line (a log, minified JSON): the one word after it
    (re.compile(r"(?i)(" + _KEY + r"[ \t]*[:=][ \t]*)" + _PLAIN + r"[^\s\"'\[{,}\]]+"), r"\1" + HIDDEN),
)


def hide(text: str) -> str:
    """`text` with every secret found replaced by "<oculto>"; the setting's name stays, so the file still reads."""
    for rx in _BY_SHAPE:
        text = rx.sub(HIDDEN, text)
    for rx, repl in _BY_NAME:
        text = rx.sub(repl, text)
    return text


def is_secret_name(name: str) -> bool:
    """A setting's own name says its value is a secret."""
    return re.search("(?i)" + _WORD, str(name or "")) is not None
