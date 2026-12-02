"""Audit2-6: what `run` records about its inputs and its model (no GPU, loopback fakes only)."""

from __future__ import annotations

import json
import shutil
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from pa.core.results import ErrorCategory, PaError
from pa.evaluation.manifest import load_manifest_file
from pa.evaluation.runner import consumed_hashes, git_commit, read_model_digest

DEVELOPMENT = Path(__file__).resolve().parents[2] / "sim" / "development"


def test_run_inputs_match_the_freeze_and_are_returned_as_hashes() -> None:
    manifests = load_manifest_file(DEVELOPMENT / "manifests.json")
    found = consumed_hashes(manifests, DEVELOPMENT / "sources", DEVELOPMENT / "freeze.json")
    assert set(found) == {m.case_id for m in manifests}


def test_a_source_edited_after_the_freeze_stops_the_run(tmp_path: Path) -> None:
    folder = tmp_path / "dev"
    shutil.copytree(DEVELOPMENT, folder, ignore=shutil.ignore_patterns("expected.json"))
    manifests = load_manifest_file(folder / "manifests.json")
    source = folder / "sources" / f"{manifests[0].case_id}.json"
    document = json.loads(source.read_text(encoding="utf-8"))
    document["connection_id"] = "edited"
    source.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(PaError) as caught:
        consumed_hashes(manifests, folder / "sources", folder / "freeze.json")
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert manifests[0].case_id in caught.value.failure.message


def test_the_commit_is_git_rev_parse_head() -> None:
    commit = git_commit()
    assert commit is not None and len(commit) == 40


class _Tags(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        body = json.dumps(
            {"models": [{"name": "m:8k", "model": "m:8k", "digest": "abc123"}]}
        ).encode()
        self.send_response(200)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        return None


def test_the_digest_is_read_from_loopback_ollama_and_a_miss_is_none() -> None:
    server = HTTPServer(("127.0.0.1", 0), _Tags)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{server.server_port}"
        assert read_model_digest(url, "m:8k") == "abc123"
        assert read_model_digest(url, "other:1") is None  # never a guess
    finally:
        server.shutdown()
    assert read_model_digest("http://127.0.0.1:1", "m:8k") is None  # unreachable
