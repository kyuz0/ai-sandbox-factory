"""Check OpenCode Web, a host-approved request and CLI chat through an installed Factory wheel."""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import urlsplit
import uuid

# A wheel installed into a private target must own both imports and CLI children.
PRIVATE = os.environ.get("FACTORY_TEST_PRIVATE_INSTALL")
ROOT = Path(PRIVATE).resolve(strict=True) if PRIVATE else Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from playwright.sync_api import expect, sync_playwright
from manager_geometry import assert_action_groups, assert_page_width, expand_creation_sections, settle_disclosures
from ai_sandbox_factory import host_platform, manager, manager_application


class Model(BaseHTTPRequestHandler):
    """Offer one local model and drive the real OpenCode tool/permission protocol."""

    def log_message(self, *args):
        pass

    def send(self, content_type, payload):
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        if self.path == "/v1/models":
            value = {"data": [{"id": "mistral-factory-test", "object": "model", "context_length": 65536}]}
        elif self.path == "/props":
            value = {"modalities": {"vision": False}}
        else:
            self.send_error(404)
            return
        self.send("application/json", json.dumps(value).encode())

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        assert body["model"] == "mistral-factory-test"
        messages = body["messages"]
        # OpenCode can append a user-role reminder after a tool result.
        # Only the explicit destination prompt should initiate a settings request.
        if (len(messages) > 1 and messages[-2]["role"] == "tool"
                and messages[-1]["role"] == "user" and "Request the docs destination" not in json.dumps(messages[-1])):
            messages = messages[:-1]
        last = messages[-1]
        tools = {item["function"]["name"]: item["function"]["parameters"] for item in body.get("tools", [])}

        def call(name, identifier, arguments):
            schema = tools[name]
            assert set(schema.get("required", [])) <= arguments.keys() <= schema["properties"].keys()
            return {
                "tool_calls": [
                    {
                        "index": 0,
                        "id": identifier,
                        "type": "function",
                        "function": {"name": name, "arguments": json.dumps(arguments)},
                    }
                ]
            }

        # Exercise the provider's actual wire IDs, including Mistral's nine-character limit.
        calls = {call["id"]: call["function"]["name"]
                 for message in messages for call in message.get("tool_calls", [])}
        returned = calls.get(last.get("tool_call_id"))
        if not tools:
            delta = {"content": "Fixture title"}
        elif last["role"] == "user" and "Terminal check" in json.dumps(last):
            delta = call("factory_sandbox_context", "call_current", {})
        elif last["role"] == "user" and "Interactive check" in json.dumps(last):
            delta = call("factory_sandbox_context", "chatcmpl-tool-first", {})
            script = """await page.setContent('<title>Viewer check</title><button style="position:fixed;inset:0;width:100%;height:100%;background:#008866" onclick="this.style.background=\\'red\\';this.textContent=\\'Clicked\\'">Click</button>');
return await page.title();"""
            other = call("factory_browser", "chatcmpl-tool-second", {"code": script})
            delta["tool_calls"].append(dict(other["tool_calls"][0], index=1))
        elif last["role"] == "user" and "Read viewer" in json.dumps(last):
            delta = call("factory_browser", "chatcmpl-tool-third", {"code": "return await page.locator('button').innerText();"})
        elif returned == "factory_browser" and "Read viewer" in json.dumps(messages):
            assert "Clicked" in last["content"]
            delta = {"content": "Verified viewer input"}
        elif returned in ("factory_browser", "factory_sandbox_context") and "Interactive check" in json.dumps(messages):
            results = messages[-2:]
            assert all(row["role"] == "tool" for row in results)
            assert len({row["tool_call_id"] for row in results}) == 2
            assert all(re.fullmatch(r"[a-zA-Z0-9]{9}", row["tool_call_id"]) for row in results)
            paired = {calls[row["tool_call_id"]]: row["content"] for row in results}
            assert "factory_sandbox_request" in paired["factory_sandbox_context"]
            assert "Viewer check" in paired["factory_browser"]
            self.server.viewer = paired["factory_browser"].split("Live browser: ")[1].strip()
            delta = {"content": "Viewer ready"}
        elif returned == "factory_sandbox_context":
            assert "docs.example.test:443" in last["content"]
            assert "factory_sandbox_request" in last["content"]
            delta = {"content": "Terminal reply verified"}
        elif last["role"] == "user" and "Request the docs destination" in json.dumps(last):
            assert "factory_sandbox_context" in json.dumps(messages[0])
            assert "/opt/sandbox/context.md" in json.dumps(messages[0])
            for hint in ("mcp.exa.ai:443", "Exa supports keyless search", "Choose another provider",
                         "first option selects randomly", "retry websearch"):
                assert hint in json.dumps(messages[0]), hint
            assert "set_web_search_enabled" not in json.dumps(tools["factory_sandbox_request"])
            assert "factory_sandbox_request" in json.dumps(messages[0])
            assert "AI Sandbox Factory workspace" in json.dumps(messages[0])
            delta = call(
                "factory_sandbox_request",
                "call_factory",
                {
                    "action": "submit",
                    "request": {
                        "version": 2,
                        "reason": "Read API documentation for this synthetic task.",
                        "changes": [
                            {
                                "type": "add_destinations",
                                "destinations": [{"host": "docs.example.test", "port": 443}],
                            }
                        ],
                    },
                },
            )
        elif returned == "factory_sandbox_request":
            assert json.loads(last["content"])["state"] == "pending"
            delta = call(
                "shell",
                "call_shell",
                {
                    "command": 'test -z "$OPENCODE_SERVER_PASSWORD$OPENCODE_PASSWORD" && pwd && echo factory-shell-safe'
                },
            )
        else:
            assert returned == "shell" and "/workspace\nfactory-shell-safe" in last["content"]
            delta = {"content": "Fixture reply from OpenCode"}
        event = {"id": "test", "object": "chat.completion.chunk", "model": body["model"], "created": 1}
        finish = "tool_calls" if "tool_calls" in delta else "stop"
        chunks = [
            dict(index=0, delta=dict(role="assistant", **delta), finish_reason=None),
            dict(index=0, delta={}, finish_reason=finish),
        ]
        data = "".join("data: " + json.dumps(dict(event, choices=[item])) + "\n\n" for item in chunks)
        self.send("text/event-stream", (data + "data: [DONE]\n\n").encode())


def check(output):
    output.mkdir(parents=True, exist_ok=True)
    with (
        tempfile.TemporaryDirectory(prefix="factory-browser-models-") as temporary,
        ThreadingHTTPServer(("127.0.0.1", 0), Model) as server,
    ):
        root = Path(temporary)
        state_root, workspace = root / "state", root / "project"
        workspace.mkdir()
        sentinel = workspace / "user.txt"
        sentinel.write_text("Keep this project.")
        name = "oc-seat-" + uuid.uuid4().hex[:8]
        manager_started = False
        thread = threading.Thread(target=server.serve_forever)
        thread.start()

        def milestone(text):
            print(text, flush=True)
            with (output / "progress.log").open("a") as log:
                log.write(text + "\n")

        def command(*args):
            reply = subprocess.run(
                [sys.executable, "-m", "ai_sandbox_factory", "--state-dir", str(state_root), *args],
                cwd=ROOT,
                capture_output=True,
                text=True,
            )
            if reply.returncode:
                raise AssertionError(f"Fixture {args[0]} exited {reply.returncode}: {reply.stderr or reply.stdout}")
            return reply

        try:
            url = manager.start(state_root)
            manager_started = True
            errors = []
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                try:
                    page = browser.new_page(viewport={"width": 1536, "height": 1024})
                    page.on("pageerror", lambda error: errors.append(str(error)))
                    page.goto(url)
                    expect(page).to_have_title("AI Sandbox Factory")
                    milestone("Creating a disposable local-model sandbox through the browser")
                    page.get_by_role("button", name="New sandbox", exact=True).click()
                    page.get_by_role("button", name="Expert", exact=True).click()
                    page.get_by_label("Sandbox name", exact=True).fill(name)
                    page.get_by_label("Coding agent", exact=True).select_option("opencode")
                    page.get_by_label("Workspace folder", exact=True).fill(str(workspace))
                    expand_creation_sections(page)
                    for label, value in (("Memory limit", "4g"), ("Local model ports", str(server.server_port))):
                        page.get_by_label(label, exact=True).fill(value)
                    for label, value in (
                        ("Container profile", "base"),
                        ("Container engine", "podman"),
                        ("Image setup", os.environ.get("FACTORY_TEST_IMAGE_SOURCE", "prebuilt")),
                        ("Network mode", "allowlist"),
                    ):
                        page.get_by_role("combobox", name=label, exact=True).select_option(value)
                    expect(page.get_by_role("combobox", name="Open with")).to_have_value("browser")
                    client = page.get_by_role("combobox", name="Open with")
                    for width in (390, 768, 1536):
                        page.set_viewport_size({"width": width, "height": 850})
                        settle_disclosures(page)
                        assert_action_groups(page)
                        assert_page_width(page)
                        client.select_option(label="OpenCode CLI")
                        expect(client).to_have_value("pi")
                        expect(client).to_be_enabled()
                        client.focus()
                        expect(client).to_be_focused()
                        client.press("ArrowUp")
                        expect(client).to_have_value("browser")
                        expect(client).to_be_enabled()
                    expect(page.get_by_label("Local model ports", exact=True)).to_have_value(
                        str(server.server_port)
                    )
                    tools = page.get_by_role("switch", name="Browser tools")
                    expect(tools).to_be_checked()
                    tools.press("Space")
                    expect(tools).not_to_be_checked()
                    tools.press("Space")
                    expect(tools).to_be_checked()
                    page.get_by_role("button", name="Review sandbox", exact=True).click()
                    expect(page.get_by_role("heading", name="Review new sandbox", exact=True)).to_be_visible()
                    expect(
                        page.get_by_text(f"local-model.internal:{server.server_port}", exact=False)
                    ).to_be_visible()
                    with page.expect_response(
                        lambda response: response.url.endswith("/api/creation/apply")
                    ) as creation_reply:
                        page.get_by_role("button", name="Create and start sandbox", exact=True).click()
                    assert creation_reply.value.status == 200, creation_reply.value.text()
                    creation_job = creation_reply.value.json()
                    creation_card = page.locator(f'[data-job-id="{creation_job["id"]}"]')
                    expect(creation_card.locator(".job-status")).to_have_attribute(
                        "data-status", re.compile("^(succeeded|failed|cancelled|uncertain)$"), timeout=1800000
                    )
                    app = manager_application.Application(state_root)
                    try:
                        receipt = app.job(creation_job["id"])
                        assert receipt["status"] == "succeeded", receipt.get("error", receipt)
                    finally:
                        app.close()
                    config = json.loads((state_root / name / "config.json").read_text())
                    assert config["primary_agent"] == "opencode" and config["network"] == "allowlist"
                    milestone("Browser-created local-model sandbox is ready")
                    page.get_by_role("navigation", name="Main navigation").get_by_role(
                        "button", name="Sandboxes", exact=True
                    ).click()
                    created = page.get_by_role("row").filter(has=page.get_by_text(name, exact=True))
                    created.get_by_role("button", name="Choose a model", exact=True).click(timeout=90000)
                    page.get_by_role("radio", name=re.compile("mistral-factory-test")).check(timeout=90000)
                    page.get_by_role("button", name="Review model choice").click()
                    with page.expect_response("**/models/apply") as chosen:
                        page.get_by_role("button", name="Apply model operation").click()
                    assert chosen.value.ok
                    status = page.locator(f'[data-job-id="{chosen.value.json()["id"]}"] .job-status')
                    expect(status).to_have_attribute("data-status", "succeeded", timeout=120000)
                    page.get_by_role("navigation", name="Main navigation").get_by_role(
                        "button", name="Sandboxes", exact=True
                    ).click()
                    with page.expect_popup() as popup:
                        created.get_by_role("button", name="Open", exact=True).click()
                    editor = popup.value
                    frame = editor.frame_locator("#editor")
                    expect(frame.get_by_role("heading", name="New session")).to_be_visible(timeout=120000)
                    editor.screenshot(path=str(output / "open.png"))
                    expect(
                        frame.get_by_role("button", name=re.compile("Choose model: .*mistral-factory-test", re.I))
                    ).to_be_visible(timeout=12000)
                    origin = editor.locator("#editor").get_attribute("data-origin")
                    probe = playwright.request.new_context()
                    try:
                        # A rejected first request returns 403. Rejection on an existing relay closes the pipe.
                        assert probe.get(origin + "/", headers={"Origin": "https://other.example.test"}).status == 403
                        assert probe.get(origin + "/api/info").status in (401, 403)
                    finally:
                        probe.dispose()
                    # Reload after the worker takes control. First navigation alone
                    # never exercises the worker's request for the embedded document.
                    frame.locator("body").evaluate("async () => { await navigator.serviceWorker.ready; }", timeout=60000)
                    with editor.expect_response(lambda response: response.url.split("#")[0] == origin + "/"
                                                and response.request.resource_type == "document") as document:
                        editor.reload(wait_until="domcontentloaded")
                    assert document.value.from_service_worker and document.value.ok, document.value.status
                    expect(frame.get_by_role("button", name="Search sessions")).to_be_visible(timeout=60000)
                    expect(
                        frame.get_by_role("button", name=re.compile("Choose model: .*mistral-factory-test", re.I))
                    ).to_be_visible(timeout=12000)
                    milestone("Verified OpenCode Web reload through its service worker")
                    editor.keyboard.type("Interactive check")
                    editor.keyboard.press("Enter")
                    expect(frame.get_by_text("Viewer ready", exact=False).first).to_be_visible(timeout=90000)
                    link = urlsplit(server.viewer)
                    assert link.scheme == "http" and link.port and link.hostname
                    assert ipaddress.ip_address(host_platform.listen_address(link.hostname)).is_loopback
                    viewer = browser.new_page()
                    viewer.goto(server.viewer)
                    viewer.wait_for_function("() => document.querySelector('#screen')?.dataset.connected === 'true'")
                    canvas = viewer.locator("canvas")

                    def wait_color(red, green, blue):
                        viewer.wait_for_function("""([r,g,b]) => {
                            const c = document.querySelector('canvas');
                            if (!c?.width || !c.height) return false;
                            const p = c.getContext('2d').getImageData(c.width/2, c.height/2, 1, 1).data;
                            return Math.abs(p[0]-r)<15 && Math.abs(p[1]-g)<15 && Math.abs(p[2]-b)<15;
                        }""", arg=[red, green, blue])

                    wait_color(0, 136, 102)
                    canvas.click()
                    wait_color(255, 0, 0)
                    viewer.close()
                    editor.bring_to_front()
                    editor.keyboard.type("Read viewer")
                    editor.keyboard.press("Enter")
                    expect(frame.get_by_text("Verified viewer input", exact=False).first).to_be_visible(timeout=60000)
                    milestone("Verified parallel calls and input through the live sandbox browser")
                    editor.keyboard.type("Request the docs destination")
                    editor.keyboard.press("Enter")
                    options = frame.get_by_role("button", name="Approval options")
                    expect(options).to_be_visible(timeout=45000)
                    editor.screenshot(path=str(output / "permission.png"))

                    # OpenCode renders the accessibility tree on a canvas. Hit the visible control.
                    def click_canvas(control):
                        box = control.bounding_box()
                        assert box and box["width"] > 0 and box["height"] > 0
                        editor.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)

                    click_canvas(options)
                    once = frame.get_by_text("Allow once", exact=True).first
                    expect(once).to_be_visible(timeout=12000)
                    click_canvas(once)
                    expect(frame.get_by_text("Fixture reply", exact=False).first).to_be_visible(timeout=45000)
                    editor.screenshot(path=str(output / "reply.png"))
                    milestone("Verified streamed reply through OpenCode Web")
                    expect(editor.locator("#request-alert")).to_be_visible(timeout=12000)
                    editor.locator("#request-alert").click()
                    expect(editor.locator("#request-approve")).to_be_enabled(timeout=15000)
                    editor.screenshot(path=str(output / "review.png"))
                    editor.locator("#request-approve").click()
                    expect(editor.locator("#request-state")).to_contain_text("Applied", timeout=90000)
                    milestone("Verified Factory request approval")
                    assert "docs.example.test:443" in (state_root / name / "allowlist.txt").read_text()
                    editor.close()
                    # End dashboard polling before handing the sandbox to the CLI.
                    page.close()
                    manager.stop(state_root)
                    manager_started = False
                    pref = output / "client.json"
                    pref.write_text(json.dumps({"mode": "cli"}))
                    command("editor", "set", name, "--settings-file", str(pref))
                    command("down", name)

                    def tmux(*args):
                        return subprocess.check_output(["tmux", "-S", str(root / "term.sock"), *args], text=True)

                    tmux(
                        "new-session",
                        "-d",
                        "-x",
                        "120",
                        "-y",
                        "40",
                        "ai-sandbox-factory",
                        "--state-dir",
                        str(state_root),
                        "open",
                        name,
                    )
                    try:
                        deadline = time.monotonic() + 120
                        while True:
                            screen = tmux("capture-pane", "-p")
                            (output / "cli.txt").write_text(screen)
                            if ("mistral-factory-test" in screen and "1 MCP" in screen) or time.monotonic() > deadline:
                                break
                            time.sleep(1)
                        assert "mistral-factory-test" in screen and "1 MCP" in screen, screen[-1600:]
                        milestone("Verified OpenCode CLI from stopped sandbox")
                        tmux("send-keys", "-l", "Terminal check")
                        deadline = time.monotonic() + 15
                        while time.monotonic() < deadline and "Terminal check" not in tmux("capture-pane", "-p"):
                            time.sleep(0.25)
                        screen = tmux("capture-pane", "-p")
                        (output / "cli-input.txt").write_text(screen)
                        assert "Terminal check" in screen, screen
                        tmux("send-keys", "Enter")
                        deadline = time.monotonic() + 60
                        while time.monotonic() < deadline:
                            screen = tmux("capture-pane", "-p")
                            (output / "cli-reply.txt").write_text(screen)
                            if "Terminal reply verified" in screen:
                                break
                            time.sleep(0.5)
                        assert "Terminal reply verified" in screen, screen[-1600:]
                        milestone("Verified CLI model response")
                    finally:
                        subprocess.run(["tmux", "-S", str(root / "term.sock"), "kill-server"])
                    assert not errors, errors
                    milestone("PASS OpenCode Web, permissions, approved request and CLI")
                except Exception:
                    if "editor" in locals() and not editor.is_closed():
                        editor.screenshot(path=str(output / "editor-failure.png"))
                    page.screenshot(path=str(output / "failure.png"), full_page=True)
                    raise
                finally:
                    browser.close()
        finally:
            if manager_started:
                manager.stop(state_root)
            if (state_root / name).is_dir():
                command("delete", name)
            server.shutdown()
            thread.join()
            assert sentinel.read_text() == "Keep this project."


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    check(args.output.resolve())
