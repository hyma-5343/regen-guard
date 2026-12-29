"""Run a synthetic end-to-end example in a temporary or new directory."""

import argparse
from pathlib import Path
import tempfile

import regen_guard as guard


def run(directory: Path) -> None:
    root, proposed = directory / "project", directory / "generated"
    root.mkdir()
    proposed.mkdir()
    policy = {"version": 1, "files": [
        {"path": "README.md", "blocks": ["stats"]},
        {"path": "cover.bin", "mode": "file"},
    ]}
    base = ("# Example project\n\nA hand-maintained introduction.\n\n"
            "<!-- regen-guard:begin stats -->\nPassed checks: 12\n"
            "<!-- regen-guard:end stats -->\n\nWritten by a person.\n").encode()
    (root / guard.CONFIG).write_bytes(guard.encode_json(policy))
    (root / ".gitignore").write_bytes(b".regen-guard/\n")
    (root / "README.md").write_bytes(base)
    (root / "cover.bin").write_bytes(b"\x00synthetic-original-asset\xff")
    guard.execute("init", root)

    local = base.replace(b"A hand-maintained introduction.", b"An introduction edited by the maintainer.")
    (root / "README.md").write_bytes(local)
    (root / "cover.bin").write_bytes(b"\x00locally-compressed-asset\xff")
    (proposed / "README.md").write_bytes(base.replace(b"Passed checks: 12", b"Passed checks: 18"))
    (proposed / "cover.bin").write_bytes(b"\x00new-generator-asset\xff")
    before = {name: (root / name).read_bytes() for name in ("README.md", "cover.bin")}
    conflict = guard.execute("apply", root, proposed)
    assert conflict["status"] == "conflict"
    assert all((root / name).read_bytes() == content for name, content in before.items())
    print("1. Changed asset + new generated asset -> conflict; project files preserved.")

    (proposed / "cover.bin").write_bytes(b"\x00synthetic-original-asset\xff")
    applied = guard.execute("apply", root, proposed)
    assert applied["status"] == "applied"
    assert (root / "README.md").read_bytes() == local.replace(b"Passed checks: 12", b"Passed checks: 18")
    assert (root / "cover.bin").read_bytes() == before["cover.bin"]
    print("2. Unchanged generated asset -> local compressed asset preserved.")
    print("3. Stats updated from 12 to 18; hand-maintained introduction preserved.")
    repeated = guard.execute("apply", root, proposed)
    assert repeated["updates"] == 0
    print("4. Repeated apply -> zero file updates.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="keep the example in a new directory")
    args = parser.parse_args()
    if args.output:
        args.output.mkdir(parents=True, exist_ok=False)
        run(args.output)
        print("Example saved. Inspect project/ and generated/ in your chosen directory.")
    else:
        with tempfile.TemporaryDirectory(prefix="regen-guard-demo-") as directory:
            run(Path(directory))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
