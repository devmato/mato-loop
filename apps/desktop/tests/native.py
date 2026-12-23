"""Exercise the Linux native viewer and real worker, without a running backend."""

import asyncio
import json
import struct
import sys
from pathlib import Path
from types import SimpleNamespace

from matoloop_agent.browser import desktop_offer
from matoloop_agent.browser_worker import BrowserWorker


async def main(session_id, agent_id):
    config = SimpleNamespace(backend_url="wss://test.invalid/api/execution-agents/connect", agent_id=agent_id)
    offer = desktop_offer(config, session_id)
    assert offer
    worker = BrowserWorker(Path.home())
    try:
        await worker.start(desktop=offer)
        assert worker.desktop
        page = worker.context.pages[0]
        await page.route("https://test.invalid/", lambda route: route.fulfill(
            content_type="text/html", body='<input><button onclick="this.textContent=42">Click me</button>'
        ))
        await page.goto("https://test.invalid/")
        reader, writer = await asyncio.open_unix_connection(worker.view_endpoint["socket"])

        async def receive(manual):
            async with asyncio.timeout(5):
                while True:
                    size = struct.unpack(">I", await reader.readexactly(4))[0]
                    packet = json.loads(await reader.readexactly(size))
                    assert packet["type"] == "state"
                    if packet["manual"] == manual:
                        break
            print(json.dumps({k: packet[k] for k in ("manual", "nativeView", "tabId", "inputEpoch")}), flush=True)
            assert await asyncio.to_thread(input) == "ok"
            return packet["nativeView"]

        view = await receive(True)
        packet = json.dumps({"kind": "native", "nativeView": view}).encode()
        writer.write(struct.pack(">I", len(packet)) + packet)
        await writer.drain()
        await worker.control(False)
        await receive(False)
        await page.click("button")
        assert await page.inner_text("button") == "42"
        await page.locator("input").press_sequentially("test")
        assert await page.input_value("input") == "test"
        assert await page.screenshot()
        await asyncio.sleep(0.7)
        await worker.control(True)
        await receive(True)
        writer.close()
        await writer.wait_closed()
        await page.evaluate("""() => {
            const link = document.createElement('a')
            link.href = URL.createObjectURL(new Blob(['hello']))
            link.download = 'test.txt'
            link.click()
        }""")
        async with asyncio.timeout(4):
            while not worker.files:
                await asyncio.sleep(0.05)
            file = next(iter(worker.files.values()))
            while file['status'] == 'pending':
                await asyncio.sleep(0.05)
            assert file['ready'] and file['size'] == 5
        other = await worker.context.new_page()
        assert len(worker.context.pages) == 2
        assert await other.screenshot()
        await other.close()
        assert len((await worker.navigation_state())["tabs"]) == 1
    finally:
        await worker.close()


asyncio.run(main(*sys.argv[1:]))
