"""The committed app build matches the sources and the emitted files it was made from (AD-36).

`app/scripts/build-meta.mjs` writes `src/pa/appserver/build_info.py`: a SHA-256 of the app sources
and one of the emitted files. This file recomputes both in Python, from the same algorithm, and
compares them with the committed constants, so a stale build, a hand-edited bundle and a swapped
file all fail here without Node installed. The algorithm is pinned twice: by a fixed vector
computed once by the Node code itself (so Python cannot only agree with itself) and by mutation
cases on a temporary copy. `build_info.py`, `static/` and `app/` belong to APP-2: a failure of
the committed-tree cases is a finding for that slice, never something to patch here.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from html.parser import HTMLParser
from pathlib import Path

import pytest

from pa.appserver import build_info

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "app"
STATIC = ROOT / "src" / "pa" / "appserver" / "static"
SCRIPT = (APP / "scripts" / "build-meta.mjs").read_text(encoding="utf-8")

# The tree of the fixed vector. Its hash was produced by the Node function `treeHash` of
# build-meta.mjs on exactly these files, never by this file's own code.
VECTOR_FILES = {
    "B.txt": b"upper\r\nline two\r\n",
    "a.txt": b"lower\nlone\rcarriage\n",
    "a/b": b"nested\r\n",
    "a-b": b"dash",
    "bin.dat": b"\x00\x01\r\n\x02\r\n",
    "café.txt": "crème\r\n".encode(),
}
VECTOR_SHA256 = (
    "b74ab2efadc112a6e20b3261addd77bef31ecebc374844669ad1a62e4defce5e"  # pragma: allowlist secret
)


def tree_hash(base: Path, paths: list[Path]) -> tuple[str, list[str]]:
    """The algorithm of `treeHash` in build-meta.mjs: sorted POSIX paths relative to `base`
    (by UTF-16 code unit, as JavaScript sorts), each as `<path>\\0<bytes>\\0`, with CRLF turned to
    LF for files that hold no NUL byte."""
    relative = sorted(
        (p.relative_to(base).as_posix() for p in paths), key=lambda text: text.encode("utf-16-be")
    )
    digest = hashlib.sha256()
    for name in relative:
        data = (base / name).read_bytes()
        if b"\0" not in data:
            data = data.decode("utf-8").replace("\r\n", "\n").encode("utf-8")
        digest.update(name.encode("utf-8") + b"\0")
        digest.update(data)
        digest.update(b"\0")
    return digest.hexdigest(), relative


def walk(path: Path) -> list[Path]:
    if not path.exists():
        return []
    if path.is_dir():
        return [p for p in sorted(path.rglob("*")) if p.is_file()]
    return [path]


def script_list(name: str) -> list[str]:
    """`const ROOTS = [...]` or `const FILES = [...]` of the Node script, read as JSON."""
    found = re.search(rf"const {name} = (\[[^\]]*\])", SCRIPT)
    assert found is not None, f"build-meta.mjs no longer declares {name}"
    return json.loads(found.group(1))


def source_files(app: Path) -> list[Path]:
    found: list[Path] = []
    for entry in (*script_list("ROOTS"), *script_list("FILES")):
        found += walk(app / entry)
    return found


def source_hash(app: Path) -> tuple[str, list[str]]:
    return tree_hash(app, source_files(app))


def output_hash(static: Path) -> tuple[str, list[str]]:
    return tree_hash(static, walk(static))


def copy_sources(target: Path) -> Path:
    for path in source_files(APP):
        destination = target / path.relative_to(APP)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, destination)
    return target


def copy_static(target: Path) -> Path:
    shutil.copytree(STATIC, target)
    return target


# --- the algorithm: a fixed vector and its edge cases -------------------------------------------


def write_tree(root: Path, files: dict[str, bytes]) -> list[Path]:
    paths = []
    for name, data in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        paths.append(path)
    return paths


def hash_of(tmp_path: Path, files: dict[str, bytes], name: str = "t") -> str:
    root = tmp_path / name
    return tree_hash(root, write_tree(root, files))[0]


def test_the_hash_of_a_fixed_tree_equals_the_one_node_computed(tmp_path: Path) -> None:
    root = tmp_path / "vector"
    digest, names = tree_hash(root, write_tree(root, VECTOR_FILES))

    assert digest == VECTOR_SHA256
    # `B` before `a` (bytes, not locale), `-` before `.` before `/`, a non-ASCII name last.
    assert names == ["B.txt", "a-b", "a.txt", "a/b", "bin.dat", "café.txt"]


def test_a_path_and_its_bytes_cannot_trade_places(tmp_path: Path) -> None:
    assert hash_of(tmp_path, {"a": b"b"}, "one") != hash_of(tmp_path, {"c": b""}, "two")
    assert hash_of(tmp_path, {"a": b"b", "c": b""}, "three") != hash_of(
        tmp_path, {"ab": b""}, "four"
    )
    assert hash_of(tmp_path, {"a": b"b\0"}, "five") != hash_of(tmp_path, {"a": b"b"}, "six")


def test_crlf_becomes_lf_only_in_text_files_and_only_as_a_pair(tmp_path: Path) -> None:
    assert hash_of(tmp_path, {"f": b"x\r\ny"}, "crlf") == hash_of(tmp_path, {"f": b"x\ny"}, "lf")
    assert hash_of(tmp_path, {"f": b"x\ry"}, "cr") != hash_of(tmp_path, {"f": b"x\ny"}, "lf2")
    assert hash_of(tmp_path, {"f": b"\0x\r\ny"}, "bin1") != hash_of(
        tmp_path, {"f": b"\0x\ny"}, "bin2"
    )


def test_a_byte_order_mark_and_a_rename_and_an_added_file_change_the_hash(tmp_path: Path) -> None:
    base = hash_of(tmp_path, {"f": b"x"}, "base")
    assert hash_of(tmp_path, {"f": b"\xef\xbb\xbfx"}, "bom") != base
    assert hash_of(tmp_path, {"g": b"x"}, "renamed") != base
    assert hash_of(tmp_path, {"f": b"x", "h": b""}, "added") != base


def test_the_script_and_this_file_read_the_same_source_and_output_lists() -> None:
    assert script_list("ROOTS") == [
        "src",
        "public",
        "design/hyaline/project/components/bundle.css",
        "design/hyaline/project/tokens.css",
    ]
    assert script_list("FILES") == [
        "index.html",
        "package.json",
        "package-lock.json",
        "vite.config.ts",
        "tsconfig.json",
    ]


# --- the committed build ------------------------------------------------------------------------


def test_the_committed_sources_hash_to_the_recorded_constant() -> None:
    digest, names = source_hash(APP)

    assert digest == build_info.SOURCE_SHA256
    assert len(names) == build_info.SOURCE_FILES


def test_the_committed_build_files_hash_to_the_recorded_constant() -> None:
    digest, names = output_hash(STATIC)

    assert digest == build_info.OUTPUT_SHA256
    assert len(names) == build_info.OUTPUT_FILES


def test_the_constants_are_sha256_hex_of_something() -> None:
    empty = hashlib.sha256(b"").hexdigest()
    for value in (build_info.SOURCE_SHA256, build_info.OUTPUT_SHA256):
        assert re.fullmatch(r"[0-9a-f]{64}", value)
        assert value != empty
    assert build_info.SOURCE_SHA256 != build_info.OUTPUT_SHA256


def test_crlf_checkouts_of_the_sources_and_the_build_still_match(tmp_path: Path) -> None:
    """`core.autocrlf` on a Windows checkout turns LF into CRLF in text files; the hash must not."""
    sources = copy_sources(tmp_path / "app")
    built = copy_static(tmp_path / "static")
    for root in (sources, built):
        for path in walk(root):
            data = path.read_bytes()
            if b"\0" not in data and path.suffix not in {".woff", ".woff2", ".png"}:
                path.write_bytes(data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))

    assert source_hash(sources)[0] == build_info.SOURCE_SHA256
    assert output_hash(built)[0] == build_info.OUTPUT_SHA256


@pytest.mark.parametrize("which", ["source", "output"])
def test_one_changed_byte_changes_only_the_matching_hash(tmp_path: Path, which: str) -> None:
    sources = copy_sources(tmp_path / "app")
    built = copy_static(tmp_path / "static")
    # The clean copies first prove equal to the committed constants, so a difference below is
    # the byte and not the copy.
    assert source_hash(sources)[0] == build_info.SOURCE_SHA256
    assert output_hash(built)[0] == build_info.OUTPUT_SHA256

    target = (sources / "src" / "main.tsx") if which == "source" else (built / "index.html")
    if not target.exists():
        target = next(p for p in walk(sources if which == "source" else built) if p.stat().st_size)
    data = bytearray(target.read_bytes())
    data[len(data) // 2] ^= 0x01
    target.write_bytes(bytes(data))

    source_after, output_after = source_hash(sources)[0], output_hash(built)[0]
    if which == "source":
        assert source_after != build_info.SOURCE_SHA256
        assert output_after == build_info.OUTPUT_SHA256
    else:
        assert output_after != build_info.OUTPUT_SHA256
        assert source_after == build_info.SOURCE_SHA256


def test_an_added_removed_or_renamed_file_changes_the_hash(tmp_path: Path) -> None:
    built = copy_static(tmp_path / "static")
    assert output_hash(built)[0] == build_info.OUTPUT_SHA256

    (built / "extra.txt").write_text("x", encoding="utf-8")
    assert output_hash(built)[0] != build_info.OUTPUT_SHA256
    (built / "extra.txt").unlink()
    assert output_hash(built)[0] == build_info.OUTPUT_SHA256

    asset = next(p for p in sorted((built / "assets").iterdir()) if p.suffix == ".css")
    asset.rename(asset.with_name("renamed" + asset.suffix))
    assert output_hash(built)[0] != build_info.OUTPUT_SHA256


def test_a_changed_lockfile_changes_the_source_hash(tmp_path: Path) -> None:
    sources = copy_sources(tmp_path / "app")
    lock = sources / "package-lock.json"
    lock.write_bytes(lock.read_bytes() + b" ")

    assert source_hash(sources)[0] != build_info.SOURCE_SHA256


def test_a_change_that_normalises_to_the_same_bytes_does_not_change_the_hash(
    tmp_path: Path,
) -> None:
    sources = copy_sources(tmp_path / "app")
    page = sources / "index.html"
    page.write_bytes(page.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))

    assert source_hash(sources)[0] == build_info.SOURCE_SHA256


# --- what the shipped page needs ----------------------------------------------------------------


class _Page(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.assets: list[str] = []
        self.inline_scripts = 0
        self.handlers = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        self.handlers += sum(1 for name, _ in attrs if name.startswith("on"))
        for key in ("src", "href"):
            value = values.get(key)
            if value and value.startswith("/assets/"):
                self.assets.append(value)
        if tag == "script" and not values.get("src"):
            self.inline_scripts += 1


def test_the_page_names_files_that_exist_and_needs_no_inline_script() -> None:
    page = _Page()
    page.feed((STATIC / "index.html").read_text(encoding="utf-8"))

    assert page.assets, "index.html should load at least one asset"
    for asset in page.assets:
        assert (STATIC / asset.lstrip("/")).is_file(), f"{asset} is named but missing"
    # The CSP is `default-src 'self'`: an inline script or handler would be blocked.
    assert page.inline_scripts == 0
    assert page.handlers == 0


def test_the_build_ships_no_source_maps_and_no_dotfiles() -> None:
    names = [p.relative_to(STATIC).as_posix() for p in walk(STATIC)]

    assert not [n for n in names if n.endswith(".map")]
    assert not [n for n in names if any(part.startswith(".") for part in n.split("/"))]
    assert "index.html" in names
    assert any(n.startswith("assets/") for n in names)
