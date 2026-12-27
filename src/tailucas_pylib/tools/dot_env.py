#!/usr/bin/env python
"""Generate a runtime `.env` from 1Password, without a container build.

The previous mechanism ran the generation *inside the application image*
(`docker compose run app /opt/app/dot_env_setup.sh`), so producing a few dozen
`KEY=value` lines required building or pulling a 4-6 GB image and having the
project checked out. This tool needs nothing but `uv`:

    uvx --from "tailucas-pylib[creds]==0.10.1" dot_env \
        --item ENV.<project> --base base.env --out .env

Each behaviour below replaces a bug observed in the shell pipeline it
supersedes:

* The output holds exactly one line per key. A duplicate key is an error, never
  a silent override -- duplicates have corrupted a real `.env` before, and are
  the reason `--lint` exists. The rendered file is re-parsed before it is
  written, so the tool cannot emit something it would itself reject.
* `$` is written as `$$`. Compose interpolates `env_file` values in its default
  `compose` format, so an unescaped `$var` is silently truncated: `A="pa$word"`
  reaches the container as `pa`. Single quotes do not help.
* Values are written atomically at 0600, so a failed run cannot leave a partial
  `.env` for compose to start with.
* Secrets are never printed. `--check` reports key *names* only, which makes it
  safe to run from CI or Ansible.

Exit codes: 0 ok, 1 error, 2 duplicate key, 40 `--check` found drift.
"""

import argparse
import contextlib
import os
import re
import sys
import tempfile
import urllib.request
from dataclasses import dataclass

from ..creds import Creds
from . import err, outl

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_DUPLICATE = 2
EXIT_DRIFT = 40

DEFAULT_MODE = 0o600
DEFAULT_OUT = ".env"

KEY_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
# Anything a dotenv parser treats specially, plus the characters compose
# reinterprets. A value matching this is written double-quoted.
NEEDS_QUOTES = re.compile(r"[\s\"'\\#]")


class DotEnvError(ValueError):
    """A `.env` document is malformed or ambiguous."""


class DuplicateKeyError(DotEnvError):
    """The same key is defined more than once; the result would be ambiguous."""


@dataclass(frozen=True)
class Entry:
    """One `KEY=value` line, with the line number it came from."""

    key: str
    value: str
    line: int


def _collapse(value: str) -> str:
    """Undo compose's `$$` escape (a literal `$` is written as `$$`)."""
    return value.replace("$$", "$")


def _unquote(raw: str, source: str, line: int) -> str:
    """Return the value of a single `KEY=<raw>` line."""
    if len(raw) >= 2 and raw.startswith('"') and raw.endswith('"'):
        body = raw[1:-1]
        chars: list[str] = []
        index = 0
        while index < len(body):
            char = body[index]
            if char == "\\" and index + 1 < len(body):
                # Compose only interprets a backslash before another backslash
                # or a double quote; anything else is a literal backslash.
                follower = body[index + 1]
                if follower in ('"', "\\"):
                    chars.append(follower)
                    index += 2
                    continue
            chars.append(char)
            index += 1
        return _collapse("".join(chars))
    if len(raw) >= 2 and raw.startswith("'") and raw.endswith("'"):
        return _collapse(raw[1:-1])
    return _collapse(raw)


def parse_dotenv(text: str, source: str = "<string>") -> list[Entry]:
    """Parse `KEY=value` lines, preserving order.

    Comments and blank lines are ignored. A duplicate key raises
    :class:`DuplicateKeyError` naming both line numbers -- that check has to
    happen, because dotenv readers silently keep the last one.
    """
    entries: list[Entry] = []
    seen: dict[str, int] = {}
    for line_number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].lstrip()
        key, separator, value = line.partition("=")
        key = key.strip()
        if not separator:
            raise DotEnvError(f"{source}:{line_number}: expected KEY=value, got {raw!r}")
        if not KEY_PATTERN.match(key):
            raise DotEnvError(f"{source}:{line_number}: invalid key {key!r}")
        if key in seen:
            raise DuplicateKeyError(
                f"{source}: duplicate key {key!r} on lines {seen[key]} and {line_number}"
            )
        seen[key] = line_number
        entries.append(Entry(key, _unquote(value.strip(), source, line_number), line_number))
    return entries


def render_value(value: str, key: str) -> str:
    """Render one value so that compose delivers it unchanged.

    Measured against Docker Compose: inside double quotes `$$` becomes `$`,
    `\\\\` becomes `\\` and `\\"` becomes `"`. A newline cannot be represented in
    an env file at all, so it is refused rather than silently turned into the
    two characters `\\n` (which is what `jq -r @tsv` did).
    """
    if "\n" in value or "\r" in value:
        raise DotEnvError(
            f"{key}: value contains a newline; an env file cannot represent it "
            "(store the material in a file and reference the path instead)"
        )
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("$", "$$")
    if value == "" or NEEDS_QUOTES.search(value):
        return f'"{escaped}"'
    return escaped


def render(
    base_text: str | None,
    base_entries: list[Entry],
    fields: dict[str, str],
    source: str,
) -> str:
    """Render the merged document.

    `base_text` supplies comments and line order; `fields` overrides any key it
    already defines and appends the rest in sorted order so the result is
    stable between runs.
    """
    lines: list[str] = []
    emitted: set[str] = set()
    by_line = {entry.line: entry for entry in base_entries}
    for line_number, raw in enumerate((base_text or "").splitlines(), start=1):
        entry = by_line.get(line_number)
        if entry is None:
            lines.append(raw.rstrip())
            continue
        value = fields.get(entry.key, entry.value)
        lines.append(f"{entry.key}={render_value(value, entry.key)}")
        emitted.add(entry.key)

    if base_text is None:
        lines.insert(0, f"# generated by dot_env from {source}; do not edit")

    extra = sorted(key for key in fields if key not in emitted)
    if extra:
        if base_text is not None and lines and lines[-1].strip():
            lines.append("")
        for key in extra:
            lines.append(f"{key}={render_value(fields[key], key)}")
    return "\n".join(lines).rstrip("\n") + "\n"


def diff_keys(current: str, wanted: str, source: str) -> list[str]:
    """Compare two documents, reporting key names only (never values)."""
    have = {entry.key: entry.value for entry in parse_dotenv(current, source)}
    want = {entry.key: entry.value for entry in parse_dotenv(wanted, source)}
    changes = [f"+ {key}" for key in sorted(set(want) - set(have))]
    changes += [f"- {key}" for key in sorted(set(have) - set(want))]
    changes += [f"~ {key}" for key in sorted(set(have) & set(want)) if have[key] != want[key]]
    return changes


def write_atomic(path: str, text: str, mode: int = DEFAULT_MODE) -> None:
    """Write `text` to `path` with fsync + rename, so a reader never sees a half file."""
    directory = os.path.dirname(os.path.abspath(path)) or "."
    descriptor, temporary = tempfile.mkstemp(dir=directory, prefix=".dot_env.", suffix=".tmp")
    try:
        os.fchmod(descriptor, mode)
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as file_pointer:
            file_pointer.write(text)
            file_pointer.flush()
            os.fsync(file_pointer.fileno())
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)
        raise


def read_source(path: str) -> str:
    """Read a local path, `-` for stdin, or an http(s) URL."""
    if path == "-":
        return sys.stdin.read()
    if path.startswith(("http://", "https://")):
        with urllib.request.urlopen(path, timeout=30) as response:  # noqa: S310 - explicit scheme check
            return str(response.read().decode("utf-8"))
    with open(path, encoding="utf-8") as file_pointer:
        return file_pointer.read()


def seed_environment(auth_file: str) -> None:
    """Load `OP_*` bootstrap values from a file; the environment still wins."""
    for entry in parse_dotenv(read_source(auth_file), source=auth_file):
        os.environ.setdefault(entry.key, entry.value)


def parse_pairs(pairs: list[str], option: str) -> dict[str, str]:
    """Parse repeated `KEY=VALUE` options."""
    parsed: dict[str, str] = {}
    for pair in pairs:
        key, separator, value = pair.partition("=")
        key = key.strip()
        if not separator or not KEY_PATTERN.match(key):
            err(f"{option} expects KEY=VALUE, got {pair!r}")
        if key in parsed:
            raise DuplicateKeyError(f"{option}: duplicate key {key!r}")
        parsed[key] = value
    return parsed


def _fail(exception: Exception) -> None:
    """Report a parse/IO failure with the exit code that matches its class."""
    err(
        str(exception),
        EXIT_DUPLICATE if isinstance(exception, DuplicateKeyError) else EXIT_ERROR,
    )


def collect_fields(item: str, sections: list[str]) -> dict[str, str]:
    """Read the fields of `sections` from the 1Password item `item`."""
    creds = Creds()
    creds.validate_creds()  # type: ignore[no-untyped-call]
    try:
        fields = creds.get_fields_from_sections(item, sections)  # type: ignore[no-untyped-call]
    except AssertionError as exception:
        err(
            f"{exception}\n"
            "No credential client is available. Provide OP_CONNECT_HOST, "
            "OP_CONNECT_TOKEN and OP_VAULT in the environment, or point "
            "--auth-file at a file that defines them."
        )
    # 1Password Connect returns `value: null` for a field that exists but is
    # empty (a STRING field with no value, for example). The shell pipeline this
    # replaces emitted `KEY=""` for those, so keep that contract rather than
    # dropping the key -- an explicitly empty variable and an unset one are not
    # the same thing to the application.
    return {key: "" if value is None else value for key, value in fields.items()}


def lint(paths: list[str]) -> None:
    """Report duplicate keys (and other defects) in existing env files."""
    duplicates = 0
    for path in paths:
        try:
            entries = parse_dotenv(read_source(path), source=path)
        except DuplicateKeyError as exception:
            duplicates += 1
            outl(f"{exception}")
            continue
        except (DotEnvError, OSError) as exception:
            err(str(exception))
        outl(f"{path}: {len(entries)} keys, no duplicates")
    if duplicates:
        err(f"{duplicates} file(s) contain duplicate keys", EXIT_DUPLICATE)


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="dot_env",
        description="Generate a runtime .env from a 1Password item (no container build).",
    )
    parser.add_argument(
        "--item",
        default=os.environ.get("DOT_ENV_ITEM"),
        help="1Password item title, e.g. ENV.simple-app (default: $DOT_ENV_ITEM)",
    )
    parser.add_argument(
        "--section",
        action="append",
        default=None,
        help="item section to read; repeatable (default: 'build' then the project "
        "name derived from --item)",
    )
    parser.add_argument(
        "--base",
        default=None,
        help="committed defaults to copy and override (path, URL, or '-' for stdin)",
    )
    parser.add_argument(
        "--out",
        default=DEFAULT_OUT,
        help=f"file to write (default: {DEFAULT_OUT})",
    )
    parser.add_argument(
        "--auth-file",
        default=None,
        help="file defining OP_CONNECT_HOST/OP_CONNECT_TOKEN/OP_VAULT; existing "
        "environment values win",
    )
    parser.add_argument(
        "--override",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="set a key after the 1Password merge (repeatable)",
    )
    parser.add_argument(
        "--require",
        action="append",
        default=[],
        metavar="KEY[,KEY]",
        help="keys that must be present (repeatable)",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help=f"do not write; exit {EXIT_DRIFT} if --out differs",
    )
    parser.add_argument(
        "--lint",
        action="extend",
        nargs="+",
        default=[],
        metavar="PATH",
        help="check existing env files for duplicate keys and exit; accepts "
        "several paths after one flag",
    )
    parser.add_argument(
        "--mode",
        default="600",
        help="file mode to write, octal (default: 600)",
    )
    parser.add_argument(
        "--verbose",
        "-v",
        action="store_true",
        help="report keys that the credential store overrides",
    )
    return parser.parse_args(argv)


def main() -> None:
    args = _parse_args(sys.argv[1:])

    if args.lint:
        lint(args.lint)
        return

    if not args.item:
        err("--item is required (or set DOT_ENV_ITEM)")

    sections = args.section
    if not sections:
        project = args.item.removeprefix("ENV.")
        if project == args.item:
            err("--section is required when --item does not start with 'ENV.'")
        sections = ["build", project]

    if args.auth_file:
        try:
            seed_environment(args.auth_file)
        except (DotEnvError, OSError) as exception:
            _fail(exception)

    base_text: str | None = None
    base_entries: list[Entry] = []
    if args.base:
        try:
            base_text = read_source(args.base)
            base_entries = parse_dotenv(base_text, source=args.base)
        except (DotEnvError, OSError) as exception:
            _fail(exception)

    fields = collect_fields(args.item, sections)
    base_values = {entry.key: entry.value for entry in base_entries}
    try:
        fields.update(parse_pairs(args.override, "--override"))
    except (DotEnvError, OSError) as exception:
        _fail(exception)

    if args.verbose:
        for key in sorted(set(fields) & set(base_values)):
            if fields[key] != base_values[key]:
                outl(f"override: {key} (from {args.item})")
        for key in sorted(set(base_values) - set(fields)):
            outl(f"keep: {key} (from --base)")

    required: list[str] = []
    for requirement in args.require:
        required.extend(key.strip() for key in requirement.split(",") if key.strip())
    missing = [key for key in required if key not in fields and key not in base_values]
    if missing:
        err(f"missing required key(s): {', '.join(sorted(missing))}")

    source = f"{args.item} sections {', '.join(sections)}"
    try:
        text = render(base_text, base_entries, fields, source)
        # The file must satisfy the same rules this tool enforces on input.
        parse_dotenv(text, source="<rendered>")
    except (DotEnvError, OSError) as exception:
        _fail(exception)

    if args.check:
        try:
            current: str | None = read_source(args.out)
        except FileNotFoundError:
            current = None
        except (DotEnvError, OSError) as exception:
            _fail(exception)
        if current is None:
            err(f"{args.out} does not exist; run without --check to create it", EXIT_DRIFT)
        try:
            changes = diff_keys(current, text, args.out)
        except (DotEnvError, OSError) as exception:
            _fail(exception)
        if changes:
            for change in changes:
                outl(change)
            err(
                f"{args.out} is out of date ({len(changes)} key(s)); regenerate it",
                EXIT_DRIFT,
            )
        outl(f"{args.out} is up to date ({len(fields)} keys)")
        return

    try:
        mode = int(args.mode, 8)
    except ValueError:
        err(f"--mode expects octal, got {args.mode!r}")
    try:
        write_atomic(args.out, text, mode)
    except OSError as exception:
        err(f"cannot write {args.out}: {exception}")
    outl(f"wrote {len(fields)} keys to {args.out} (mode {mode:04o})")


if __name__ == "__main__":
    main()
