"""Shared pytest fixtures, including an executable fake `codex` binary."""

from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path

import pytest

FAKE_CODEX_SCRIPT = f'''#!{sys.executable}
import json
import os
import subprocess
import sys
import time
from pathlib import Path


def _parse_exec_args(args: list[str]) -> dict:
    parsed = {{
        "argv": args,
        "flags": [],
        "sandbox": None,
        "color": None,
        "output_file": None,
        "cwd": None,
        "output_schema": None,
        "model": None,
        "config": [],
        "prompt_arg": None,
    }}
    i = 0
    while i < len(args):
        tok = args[i]
        if tok in {{
            "--ephemeral",
            "--ignore-user-config",
            "--ignore-rules",
            "--skip-git-repo-check",
            "--json",
        }}:
            parsed["flags"].append(tok)
            i += 1
        elif tok in {{"-s", "--sandbox"}} and i + 1 < len(args):
            parsed["sandbox"] = args[i + 1]
            i += 2
        elif tok == "--color" and i + 1 < len(args):
            parsed["color"] = args[i + 1]
            i += 2
        elif tok in {{"-o", "--output-last-message"}} and i + 1 < len(args):
            parsed["output_file"] = args[i + 1]
            i += 2
        elif tok in {{"-C", "--cd"}} and i + 1 < len(args):
            parsed["cwd"] = args[i + 1]
            i += 2
        elif tok == "--output-schema" and i + 1 < len(args):
            parsed["output_schema"] = args[i + 1]
            i += 2
        elif tok in {{"-m", "--model"}} and i + 1 < len(args):
            parsed["model"] = args[i + 1]
            i += 2
        elif tok in {{"-c", "--config"}} and i + 1 < len(args):
            parsed["config"].append(args[i + 1])
            i += 2
        elif tok == "-":
            parsed["prompt_arg"] = "-"
            i += 1
        else:
            parsed["prompt_arg"] = tok
            i += 1
    return parsed


def main() -> int:
    argv = sys.argv[1:]
    if argv == ["--version"]:
        rc = int(os.environ.get("FAKE_CODEX_VERSION_RC", "0"))
        ver = os.environ.get("FAKE_CODEX_VERSION", "codex-cli 0.172.0")
        if rc == 0:
            print(ver, flush=True)
        else:
            print(ver, file=sys.stderr, flush=True)
        return rc

    if argv == ["login", "status"]:
        rc = int(os.environ.get("FAKE_CODEX_LOGIN_RC", "0"))
        # Real codex CLI prints login status exclusively to stderr.
        if rc == 0:
            print("Logged in using ChatGPT", file=sys.stderr, flush=True)
        else:
            print("Not logged in", file=sys.stderr, flush=True)
        return rc

    if not argv or argv[0] != "exec":
        print(f"error: unexpected subcommand: {{argv}}", file=sys.stderr, flush=True)
        return 2

    mode = os.environ.get("FAKE_CODEX_MODE", "success")
    if mode == "exit2":
        print("error: unexpected argument '--unknown-flag-xyz' found", file=sys.stderr, flush=True)
        return 2

    parsed = _parse_exec_args(argv[1:])

    if parsed["cwd"] and not os.path.isdir(parsed["cwd"]):
        print("Error: No such file or directory (os error 2)", file=sys.stderr, flush=True)
        return 1

    prompt = sys.stdin.read() if parsed["prompt_arg"] == "-" else (parsed["prompt_arg"] or "")
    if not prompt.strip():
        print("No prompt provided via stdin.", file=sys.stderr, flush=True)
        return 1

    record_path = os.environ.get("FAKE_CODEX_RECORD_PATH")
    if record_path:
        record = {{
            "argv": sys.argv,
            "cwd": os.getcwd(),
            "parsed": parsed,
            "prompt": prompt,
        }}
        Path(record_path).write_text(json.dumps(record, indent=2), encoding="utf-8")

    out_file = Path(parsed["output_file"]) if parsed["output_file"] else None

    if mode == "timeout":
        print(json.dumps({{"type": "thread.started", "thread_id": "thr_timeout_1"}}), flush=True)
        child_pid_file = os.environ.get("FAKE_CODEX_CHILD_PID_FILE")
        child = subprocess.Popen(["sleep", "30"])
        if child_pid_file:
            Path(child_pid_file).write_text(str(child.pid), encoding="utf-8")
        time.sleep(float(os.environ.get("FAKE_CODEX_SLEEP", "10")))
        return 0

    if mode == "fail_json":
        if out_file is not None:
            out_file.write_text("", encoding="utf-8")
        print(json.dumps({{"type": "thread.started", "thread_id": "thr_fail_1"}}), flush=True)
        print(json.dumps({{"type": "turn.started"}}), flush=True)
        print(json.dumps({{"type": "error", "message": "Model foo does not exist"}}), flush=True)
        print(
            json.dumps(
                {{"type": "turn.failed", "error": {{"message": "Model foo does not exist"}}}}
            ),
            flush=True,
        )
        return 1

    if mode == "empty_o_fallback":
        if out_file is not None:
            out_file.write_text("", encoding="utf-8")
        print(json.dumps({{"type": "thread.started", "thread_id": "thr_fb_1"}}), flush=True)
        print(
            json.dumps(
                {{
                    "type": "item.completed",
                    "item": {{"id": "item_1", "type": "agent_message", "text": "FALLBACK_ANSWER"}},
                }}
            ),
            flush=True,
        )
        print(
            json.dumps(
                {{
                    "type": "turn.completed",
                    "usage": {{
                        "input_tokens": 10,
                        "output_tokens": 2,
                        "reasoning_output_tokens": 5,
                    }},
                }}
            ),
            flush=True,
        )
        return 0

    if mode == "warning":
        answer = "ANSWER_WITH_WARNING"
        if out_file is not None:
            out_file.write_text(answer, encoding="utf-8")
        print(json.dumps({{"type": "thread.started", "thread_id": "thr_warn_1"}}), flush=True)
        print(
            json.dumps(
                {{
                    "type": "item.completed",
                    "item": {{
                        "id": "item_0",
                        "type": "error",
                        "message": (
                            "Configured service tier `ultrafast` is not advertised "
                            "as supported; tier omitted."
                        ),
                    }},
                }}
            ),
            flush=True,
        )
        print(
            json.dumps(
                {{
                    "type": "item.completed",
                    "item": {{"id": "item_1", "type": "agent_message", "text": answer}},
                }}
            ),
            flush=True,
        )
        print(
            json.dumps(
                {{
                    "type": "turn.completed",
                    "usage": {{
                        "input_tokens": 12,
                        "output_tokens": 4,
                        "reasoning_output_tokens": 7,
                    }},
                }}
            ),
            flush=True,
        )
        return 0

    if mode == "malformed_jsonl":
        answer = "ANSWER_AFTER_NOISE"
        if out_file is not None:
            out_file.write_text(answer, encoding="utf-8")
        print("", flush=True)
        print("NOT_JSON_TELEMETRY_LINE", flush=True)
        print("42", flush=True)
        print(json.dumps({{"type": "thread.started", "thread_id": "thr_mal_1"}}), flush=True)
        print(
            json.dumps(
                {{
                    "type": "item.completed",
                    "item": {{"id": "item_1", "type": "agent_message", "text": answer}},
                }}
            ),
            flush=True,
        )
        print(
            json.dumps(
                {{"type": "turn.completed", "usage": {{"input_tokens": 8, "output_tokens": 3}}}}
            ),
            flush=True,
        )
        return 0

    if mode == "schema_json":
        schema_data = {{}}
        if parsed["output_schema"]:
            schema_data = json.loads(Path(parsed["output_schema"]).read_text(encoding="utf-8"))
        answer = json.dumps({{"status": "ok", "schema_title": schema_data.get("title", "none")}})
        if out_file is not None:
            out_file.write_text(answer, encoding="utf-8")
        print(json.dumps({{"type": "thread.started", "thread_id": "thr_schema_1"}}), flush=True)
        print(
            json.dumps(
                {{
                    "type": "item.completed",
                    "item": {{"id": "item_1", "type": "agent_message", "text": answer}},
                }}
            ),
            flush=True,
        )
        print(
            json.dumps(
                {{"type": "turn.completed", "usage": {{"input_tokens": 15, "output_tokens": 6}}}}
            ),
            flush=True,
        )
        return 0

    # Default "success"
    answer = os.environ.get("FAKE_CODEX_ANSWER", "DERIVED_OK")
    if out_file is not None:
        out_file.write_text(answer, encoding="utf-8")
    print(json.dumps({{"type": "thread.started", "thread_id": "thr_ok_1"}}), flush=True)
    print(json.dumps({{"type": "turn.started"}}), flush=True)
    print(
        json.dumps(
            {{
                "type": "item.completed",
                "item": {{"id": "item_0", "type": "reasoning", "text": "thinking"}},
            }}
        ),
        flush=True,
    )
    print(
        json.dumps(
            {{
                "type": "item.completed",
                "item": {{"id": "item_1", "type": "agent_message", "text": "STREAM_FALLBACK"}},
            }}
        ),
        flush=True,
    )
    print(
        json.dumps(
            {{
                "type": "turn.completed",
                "usage": {{
                    "input_tokens": 20,
                    "cached_input_tokens": 5,
                    "cache_write_input_tokens": 0,
                    "output_tokens": 10,
                    "reasoning_output_tokens": 13,
                }},
            }}
        ),
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''


@pytest.fixture
def make_fake_codex(tmp_path: Path) -> Callable[[str], Path]:
    """Create an executable fake codex script under tmp_path."""

    def _create(name: str = "fake-codex") -> Path:
        script_path = tmp_path / name
        script_path.write_text(FAKE_CODEX_SCRIPT, encoding="utf-8")
        script_path.chmod(0o755)
        return script_path

    return _create


@pytest.fixture
def fake_codex(
    make_fake_codex: Callable[[str], Path],
    monkeypatch: pytest.MonkeyPatch,
) -> Path:
    """Create fake-codex and wire ASTRA_CODEX_BIN to it."""
    path = make_fake_codex("fake-codex")
    monkeypatch.setenv("ASTRA_CODEX_BIN", str(path))
    return path
