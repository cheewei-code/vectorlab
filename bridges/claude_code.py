"""VectorLab custom-agent bridge for the Claude Code CLI.

Uses the `claude` login on this machine (a claude.ai subscription or an API key),
so no ANTHROPIC_API_KEY is needed. VectorLab sends {task, image, images, width,
height, prompt} on stdin; this prints one scene JSON document on stdout.

It reads every entry in `images`, so it supports refinement: set "refine": true
on its connection.

Extra arguments are passed to `claude`, e.g. `--model opus`.
"""
import json
from pathlib import Path
import subprocess
import sys

TIMEOUT = 230  # VectorLab stops the bridge at 240 seconds.


def main():
    request = json.load(sys.stdin)
    image = Path(request["image"])
    images = request.get("images") or [{"label": "Source image", "path": str(image)}]
    listing = "\n".join(f"{index}. {entry['label']}: {entry['path']}"
                        for index, entry in enumerate(images, 1))
    prompt = (
        f"Use the Read tool to view each of these images, in order:\n{listing}\n"
        f"The source canvas is {request['width']}x{request['height']} pixels.\n\n"
        f"{request['prompt']}\n\n"
        "Reply with the scene JSON object only: no prose and no code fence."
    )
    argv = [
        "claude", "-p",
        "--output-format", "json",
        "--tools", "Read",
        "--allowedTools", "Read",
        "--permission-mode", "dontAsk",
        "--no-session-persistence",
        "--strict-mcp-config",
        "--setting-sources", "user",
        *sys.argv[1:],
    ]
    try:
        result = subprocess.run(argv, input=prompt, capture_output=True, text=True,
                                cwd=image.parent, timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        sys.exit("claude-code bridge: Claude Code timed out")
    if result.returncode != 0:
        sys.stderr.write(result.stderr or result.stdout)
        sys.exit(f"claude-code bridge: claude exited with status {result.returncode}")
    try:
        reply = json.loads(result.stdout)
    except ValueError:
        sys.exit("claude-code bridge: unreadable output from claude")
    if reply.get("is_error"):
        sys.exit(f"claude-code bridge: {reply.get('result') or reply.get('subtype')}")
    text = reply.get("result", "").strip()
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        sys.exit("claude-code bridge: Claude did not return a JSON object")
    sys.stdout.write(text[start:end + 1])


if __name__ == "__main__":
    main()
