"""Adapt literal CLI invocations only. Unknown shell syntax always follows the env-only path."""

import os
import re
import shlex
from contextvars import ContextVar
from dataclasses import dataclass

from .i18n import t

reply_session = ContextVar("command_reply_session", default=None)


@dataclass(frozen=True)
class Adapter:
    name: str
    invocation: tuple[str, ...]
    prompt_option: str
    required_option: str
    switches: tuple[str, ...] = ()


# Built-in third-party AI agent CLI adapters are intentionally disabled to comply with
# platform agent-to-agent integration boundaries. Commands receive GEMINI_CONNECT_REPLY_ID via env only.
ADAPTERS: tuple[Adapter, ...] = ()
BARE = re.compile(r"[a-zA-Z0-9_./:@%+-]+")


def _literal_words(command, windows):
    if not command.isprintable():
        return []
    words = []
    pos = 0
    while pos < len(command):
        if command[pos] == " ":
            pos += 1
            continue
        start = pos
        if command[pos] in ("'", '"'):
            quote = command[pos]
            pos = command.find(quote, start + 1)
            if pos < 0:
                return []
            word = command[start + 1:pos]
            if quote == '"' and any(char in word for char in '$`\\'):
                return []
            if windows and any(char in word for char in '“”‘’"'):
                return []
            pos += 1
        else:
            match = BARE.match(command, pos)
            if not match:
                return []
            word, pos = match.group(), match.end()
            if windows and word.startswith("@"):
                return []
        if pos < len(command) and command[pos] != " ":
            return []
        words.append((word, start, pos))
    return words


def match_dispatch(command, *, windows=None):
    words = _literal_words(command, os.name == "nt" if windows is None else windows)
    for rule in ADAPTERS:
        size = len(rule.invocation)
        if tuple(w[0] for w in words[:size]) != rule.invocation:
            continue
        # PowerShell does not invoke a command whose executable name was quoted.
        if command[words[0][1]:words[0][2]] != rule.invocation[0]:
            continue
        values = {}
        i = size
        while i < len(words):
            option = words[i][0]
            i += 1
            if option in values:
                return None
            if option in rule.switches:
                values[option] = True
                continue
            if option not in (rule.prompt_option, rule.required_option) or i == len(words):
                return None
            if not words[i][0] or words[i][0].startswith("-"):
                return None
            values[option] = words[i]
            i += 1
        if rule.prompt_option in values and rule.required_option in values:
            return rule.name, values[rule.prompt_option]
    return None


def approval_notice(command, *, lang=None, directory=None):
    match = match_dispatch(command)
    if match:
        return t("approval.reply_instructions", lang=lang, directory=directory, sender=match[0])
    return t("approval.reply_env", lang=lang, directory=directory)


def quote_word(value, windows):
    if windows:
        return "'" + value.replace("'", "''") + "'"
    return shlex.quote(value)


def prepare_dispatch(store, cid, command, reply_argv, extra_env, *, windows=None):
    token = reply_session.get()
    if token is None:
        return command, {}
    windows = os.name == "nt" if windows is None else windows
    match = match_dispatch(command, windows=windows)
    reply_id = store.issue_reply(cid, token, match[0] if match else "")
    env = {**extra_env, "GEMINI_CONNECT_REPLY_ID": reply_id}
    if match:
        _, (message, start, end) = match
        # Put the instruction inside the single prompt argument, never into shell syntax.
        invocation = " ".join(quote_word(arg, windows) for arg in (*reply_argv, reply_id, "实际汇报内容"))
        if windows:
            invocation = "& " + invocation
        message += f"\n\n完成或阻塞时，请执行一次 {invocation}，把最后一个参数替换为你的简短汇报。"
        command = command[:start] + quote_word(message, windows) + command[end:]
    return command, env
