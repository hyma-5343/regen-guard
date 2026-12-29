"""Review generated updates while preserving hand-maintained content."""

from __future__ import annotations

import argparse
import base64
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import sys
import tempfile

__version__ = "0.1.0"
CONFIG = ".regen-guard.json"
PRIVATE = ".regen-guard"
STATE = PRIVATE + "/state.json"
JOURNAL = PRIVATE + "/transaction.json"
MAX_FILE = 16 * 1024 * 1024
MAX_TOTAL = 48 * 1024 * 1024
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
MARKER = re.compile(rb"<!-- regen-guard:(begin|end) ([A-Za-z0-9][A-Za-z0-9_.-]{0,63}) -->")
DIGEST = re.compile(r"[a-f0-9]{64}")
RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)),
            *(f"lpt{i}" for i in range(1, 10))}


class GuardError(Exception):
    """A rejected operation that callers can show without file contents."""


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def encode_json(value: dict) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode()


def decode_json(data: bytes) -> dict:
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise GuardError("duplicate JSON key")
            result[key] = value
        return result

    try:
        value = json.loads(data, object_pairs_hook=unique)
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise GuardError("invalid JSON document") from exc
    if not isinstance(value, dict):
        raise GuardError("expected a JSON object")
    return value


def relative_path(value: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 240:
        raise GuardError("invalid policy path")
    parts = value.split("/")
    if PurePosixPath(value).is_absolute() or any(
        not part or part in {".", ".."} or part.endswith((" ", "."))
        or any(ord(char) < 32 or char in '\\:<>"|?*' for char in part)
        or part.split(".")[0].casefold() in RESERVED
        or part.casefold() in {".git", PRIVATE, CONFIG}
        for part in parts
    ):
        raise GuardError("policy paths must be portable, relative, and outside private metadata")
    return value


def safe_path(root: Path, name: str) -> Path:
    """Refuse links and Windows junctions, including parent components."""
    current = root
    for part in name.split("/"):
        if part in {"", ".", ".."} or "\\" in part:
            raise GuardError("invalid internal path")
        current = current / part
        try:
            info = current.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise GuardError("links and junctions are unsupported")
    return current


def read_file(root: Path, name: str, limit: int = MAX_FILE) -> bytes:
    path = safe_path(root, name)
    if not path.is_file():
        raise GuardError(f"required regular file is missing: {name}")
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise GuardError(f"file exceeds size limit: {name}")
    return data


def atomic_write(root: Path, name: str, data: bytes) -> None:
    path = safe_path(root, name)
    mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o600
    descriptor, temporary = tempfile.mkstemp(prefix=".regen-guard-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, mode)
        safe_path(root, name)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


@contextmanager
def locked(root: Path):
    directory = safe_path(root, PRIVATE)
    directory.mkdir(exist_ok=True)
    path = safe_path(root, PRIVATE + "/lock")
    stream = path.open("a+b")
    acquired = False
    try:
        if path.stat().st_size == 0:
            stream.write(b"0")
            stream.flush()
        stream.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            acquired = True
        except OSError as exc:
            raise GuardError("another regen-guard command holds the project lock") from exc
        yield
    finally:
        if acquired:
            stream.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
        stream.close()


def load_policy(root: Path) -> tuple[dict, bytes]:
    raw = read_file(root, CONFIG, 64 * 1024)
    policy = decode_json(raw)
    if set(policy) != {"version", "files"} or type(policy["version"]) is not int or policy["version"] != 1:
        raise GuardError("unsupported policy schema")
    files = policy["files"]
    if not isinstance(files, list) or not 1 <= len(files) <= 64:
        raise GuardError("policy requires 1 to 64 files")
    seen = []
    for entry in files:
        if not isinstance(entry, dict):
            raise GuardError("invalid policy entry")
        name = relative_path(entry.get("path"))
        folded = name.casefold()
        if any(folded == old or folded.startswith(old + "/") or old.startswith(folded + "/") for old in seen):
            raise GuardError("policy paths overlap or differ only in case")
        seen.append(folded)
        if set(entry) == {"path", "mode"} and entry["mode"] == "file":
            continue
        blocks = entry.get("blocks")
        if set(entry) != {"path", "blocks"} or not isinstance(blocks, list) or not 1 <= len(blocks) <= 64:
            raise GuardError("choose blocks or mode=file for each policy entry")
        if any(not isinstance(block, str) or not NAME.fullmatch(block) for block in blocks):
            raise GuardError("invalid block name")
        if len(set(blocks)) != len(blocks):
            raise GuardError("duplicate configured block")
    return policy, raw


def spans(data: bytes) -> dict[str, tuple[int, int, bytes]]:
    try:
        data.decode("utf-8-sig")
    except UnicodeError as exc:
        raise GuardError("block files require UTF-8") from exc
    if b"\x00" in data or b"\r" in data.replace(b"\r\n", b""):
        raise GuardError("unsupported text encoding or line endings")
    found = {}
    active = None
    offset = 0
    for line in data.splitlines(keepends=True):
        marker_line = line.rstrip(b"\r\n")
        if offset == 0:
            marker_line = marker_line.removeprefix(b"\xef\xbb\xbf")
        match = MARKER.fullmatch(marker_line)
        if match:
            kind, raw_name = match.groups()
            name = raw_name.decode("ascii")
            if kind == b"begin":
                if active is not None or name in found or not line.endswith(b"\n"):
                    raise GuardError("nested, duplicate, or incomplete block marker")
                active = (name, offset + len(line), b"\r\n" if line.endswith(b"\r\n") else b"\n")
            else:
                if active is None or active[0] != name:
                    raise GuardError("unmatched block marker")
                found[name] = (active[1], offset, active[2])
                active = None
        elif b"<!-- regen-guard:" in line:
            raise GuardError("block markers must occupy a complete line")
        offset += len(line)
    if active is not None:
        raise GuardError("unterminated block marker")
    return found


def units(entry: dict, data: bytes) -> dict[str, bytes]:
    if entry.get("mode") == "file":
        return {"$file": data}
    positions = spans(data)
    if not set(entry["blocks"]) <= positions.keys():
        raise GuardError(f"configured block is missing: {entry['path']}")
    return {name: data[positions[name][0]:positions[name][1]].replace(b"\r\n", b"\n")
            for name in entry["blocks"]}


def ensure_no_pending(root: Path) -> None:
    if safe_path(root, JOURNAL).exists():
        raise GuardError("interrupted transaction exists; run recover before continuing")


def initialize(root: Path) -> dict:
    with locked(root):
        ensure_no_pending(root)
        if safe_path(root, STATE).exists():
            raise GuardError("baseline already exists")
        policy, raw = load_policy(root)
        baseline = {}
        total = 0
        for entry in policy["files"]:
            data = read_file(root, entry["path"])
            total += len(data)
            baseline[entry["path"]] = {key: digest(value) for key, value in units(entry, data).items()}
        if total > MAX_TOTAL:
            raise GuardError("configured files exceed total size limit")
        state = {"version": 1, "config_sha256": digest(raw), "units": baseline}
        atomic_write(root, STATE, encode_json(state))
        return {"command": "init", "status": "initialized", "files": len(baseline)}


@dataclass
class Plan:
    rows: list[dict]
    writes: dict[str, bytes]
    before: dict[str, bytes]
    state: bytes
    policy_digest: str

    @property
    def conflicts(self) -> bool:
        return any(row["status"] == "conflict" for row in self.rows)

    def report(self, command: str) -> dict:
        return {"command": command, "status": "conflict" if self.conflicts else "safe",
                "updates": len(self.writes), "units": self.rows}


def make_plan(root: Path, proposal: Path) -> Plan:
    ensure_no_pending(root)
    if root == proposal:
        raise GuardError("proposal must be a separate directory")
    policy, raw = load_policy(root)
    state_raw = read_file(root, STATE, 1024 * 1024)
    state = decode_json(state_raw)
    if set(state) != {"version", "config_sha256", "units"} or type(state["version"]) is not int or state["version"] != 1:
        raise GuardError("unsupported baseline schema")
    if state["config_sha256"] != digest(raw):
        raise GuardError("policy changed since initialization")
    baseline = state["units"]
    if not isinstance(baseline, dict) or set(baseline) != {entry["path"] for entry in policy["files"]}:
        raise GuardError("baseline file list does not match policy")
    rows, writes, before, next_units = [], {}, {STATE: state_raw}, {}
    current_total = proposed_total = merged_total = 0
    for entry in policy["files"]:
        path = entry["path"]
        current, proposed = read_file(root, path), read_file(proposal, path)
        current_total += len(current)
        proposed_total += len(proposed)
        if max(current_total, proposed_total) > MAX_TOTAL:
            raise GuardError("configured files exceed total size limit")
        local_units, proposed_units = units(entry, current), units(entry, proposed)
        saved = baseline[path]
        if not isinstance(saved, dict) or set(saved) != set(local_units) or any(
            not isinstance(value, str) or not DIGEST.fullmatch(value) for value in saved.values()
        ):
            raise GuardError("baseline units are invalid")
        replacements = {}
        next_units[path] = {}
        for key, local in local_units.items():
            candidate = proposed_units[key]
            local_hash, proposed_hash = digest(local), digest(candidate)
            base_hash = saved[key]
            if local_hash == proposed_hash:
                status = "unchanged" if base_hash == proposed_hash else "adopted"
            elif proposed_hash == base_hash:
                status = "preserved"
            elif local_hash == base_hash:
                status = "update"
                replacements[key] = candidate
            else:
                status = "conflict"
            rows.append({"path": path, "unit": key, "status": status})
            next_units[path][key] = proposed_hash
        merged = current
        if entry.get("mode") == "file":
            merged = replacements.get("$file", current)
        elif replacements:
            positions = spans(current)
            for key in sorted(replacements, key=lambda name: positions[name][0], reverse=True):
                start, end, newline = positions[key]
                merged = merged[:start] + replacements[key].replace(b"\n", newline) + merged[end:]
        merged_total += len(merged)
        if len(merged) > MAX_FILE or merged_total > MAX_TOTAL:
            raise GuardError("merged output exceeds size limit")
        if merged != current:
            before[path], writes[path] = current, merged
    next_state = encode_json({"version": 1, "config_sha256": digest(raw), "units": next_units})
    return Plan(rows, writes, before, next_state, digest(raw))


def restore_transaction(root: Path) -> int:
    policy, raw = load_policy(root)
    journal = decode_json(read_file(root, JOURNAL, 3 * MAX_TOTAL))
    if set(journal) != {"version", "config_sha256", "entries"} or type(journal["version"]) is not int or journal["version"] != 1 or journal["config_sha256"] != digest(raw):
        raise GuardError("recovery journal does not match policy")
    allowed = {entry["path"] for entry in policy["files"]} | {STATE}
    entries = journal["entries"]
    if not isinstance(entries, list) or not 1 <= len(entries) <= len(allowed):
        raise GuardError("invalid recovery entry list")
    decoded, seen, total = [], set(), 0
    for item in entries:
        if not isinstance(item, dict) or set(item) != {"path", "before", "after_sha256"}:
            raise GuardError("invalid recovery entry")
        name, after = item["path"], item["after_sha256"]
        if not isinstance(name, str) or name not in allowed or name in seen or not isinstance(after, str) or not DIGEST.fullmatch(after):
            raise GuardError("invalid recovery target")
        seen.add(name)
        try:
            original = base64.b64decode(item["before"], validate=True)
        except (ValueError, TypeError) as exc:
            raise GuardError("invalid recovery backup") from exc
        total += len(original)
        if len(original) > MAX_FILE or total > MAX_TOTAL + 1024 * 1024:
            raise GuardError("recovery backups exceed size limit")
        current = read_file(root, name)
        if digest(current) not in {digest(original), after}:
            raise GuardError(f"file changed after interruption; recovery refused: {name}")
        decoded.append((name, original, digest(current)))
    for name, original, expected in decoded:
        if digest(read_file(root, name)) != expected:
            raise GuardError("file changed during recovery")
        atomic_write(root, name, original)
    safe_path(root, JOURNAL).unlink()
    return len(decoded)


def apply_plan(root: Path, plan: Plan) -> None:
    if plan.conflicts:
        raise GuardError("conflicting plan cannot be applied")
    writes = dict(plan.writes)
    if plan.state != plan.before[STATE]:
        writes[STATE] = plan.state
    if not writes:
        return
    if digest(read_file(root, CONFIG)) != plan.policy_digest:
        raise GuardError("policy changed after preflight")
    for name in writes:
        if read_file(root, name) != plan.before[name]:
            raise GuardError(f"file changed after preflight: {name}")
    journal = {"version": 1, "config_sha256": plan.policy_digest, "entries": [
        {"path": name, "before": base64.b64encode(plan.before[name]).decode("ascii"),
         "after_sha256": digest(data)} for name, data in writes.items()
    ]}
    atomic_write(root, JOURNAL, encode_json(journal))
    try:
        for name, data in writes.items():
            if digest(read_file(root, CONFIG)) != plan.policy_digest or read_file(root, name) != plan.before[name]:
                raise GuardError("file or policy changed during apply")
            atomic_write(root, name, data)
        safe_path(root, JOURNAL).unlink()
    except (OSError, GuardError):
        try:
            restore_transaction(root)
        except (OSError, GuardError):
            raise GuardError("apply interrupted; local backups remain; run recover") from None
        raise GuardError("apply failed; transaction rolled back") from None


def execute(command: str, root: Path, proposal: Path | None = None) -> dict:
    root = root.resolve(strict=True)
    if not root.is_dir():
        raise GuardError("root must be a directory")
    if command == "init":
        return initialize(root)
    with locked(root):
        if command == "recover":
            if not safe_path(root, JOURNAL).exists():
                return {"command": command, "status": "nothing_to_recover"}
            count = restore_transaction(root)
            return {"command": command, "status": "rolled_back", "files": count}
        if proposal is None:
            raise GuardError("proposal directory is required")
        plan = make_plan(root, proposal.resolve(strict=True))
        report = plan.report(command)
        if command == "apply" and not plan.conflicts:
            apply_plan(root, plan)
            report["status"] = "applied"
        return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("init", "check", "apply", "recover"):
        command = commands.add_parser(name)
        command.add_argument("--root", type=Path, default=Path("."))
        command.add_argument("--json", action="store_true", dest="as_json")
        if name in {"check", "apply"}:
            command.add_argument("--proposal", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        result = execute(args.command, args.root, getattr(args, "proposal", None))
    except GuardError as exc:
        result = {"command": args.command, "status": "error", "message": str(exc)}
    except OSError as exc:
        result = {"command": args.command, "status": "error",
                  "message": f"filesystem operation failed ({type(exc).__name__})"}
    if args.as_json:
        print(json.dumps(result, ensure_ascii=False))
    else:
        print(result["status"])
        for row in result.get("units", []):
            print(f"  {row['status']:10} {row['path']} [{row['unit']}]")
        if "message" in result:
            print(result["message"])
    return {"conflict": 1, "error": 2}.get(result["status"], 0)


if __name__ == "__main__":
    sys.exit(main())
