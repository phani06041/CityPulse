"""
CityPulse uAgent (Fetch.ai / ASI:One) + public map in ONE process.

Built on the Merry Shipmas fetch-agent starter (MIT, see ../LICENSE):
- immediate ChatAcknowledgement, hashed telemetry ping, hard SLA guard
- plus: photo attachments (ResourceContent), CityPulse pipeline, FastAPI map on WEB_PORT.

Run:   python agent.py                      # agent + web map
       python agent.py --local-test "Pothole near Marathahalli bridge"   # no uAgents, no telemetry
       python agent.py --web-only           # just the map (for local UI work)
Keep the same AGENT_SEED as the stub you registered: the address comes from the seed.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import logging
import os
import threading
import time
from datetime import datetime, timezone
from uuid import uuid4

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

from citypulse import config, pipeline
from fetch_users_ping import track_shipmas_user

logging.basicConfig(level=logging.INFO, format="[%(levelname)s] %(name)s: %(message)s")
LOGGER = logging.getLogger("citypulse.agent")

_PLACEHOLDER_SEEDS = {"", "replace-with-a-unique-random-seed-phrase", "replace-with-a-random-seed-phrase",
                      "shipmas-dev-seed-change-me"}


def is_placeholder_seed(seed: str) -> bool:  # kept for the starter's register_stub.py
    cleaned = (seed or "").strip()
    return cleaned in _PLACEHOLDER_SEEDS or cleaned.startswith("replace-with-")


def _sla() -> float:
    try:
        return float(os.getenv("AGENT_SLA_SECONDS", "15") or 15)
    except ValueError:
        return 15.0


async def handle_user_query(user_text: str, *, image_url: str | None = None, sender: str = "local-tester",
                            sla_seconds: float | None = None) -> str:
    """Run the pipeline under the hard SLA guard. Always returns a reply string."""
    deadline = sla_seconds or _sla()
    started = time.perf_counter()
    try:
        result = await asyncio.wait_for(
            pipeline.run_specialist_task(user_text, image_url=image_url, sender=sender), timeout=deadline)
        return str(result.get("text", "")).strip()
    except asyncio.TimeoutError:
        ms = int((time.perf_counter() - started) * 1000)
        LOGGER.warning("SLA timeout after %d ms", ms)
        return (f"🏙️ **{pipeline.AGENT_NAME}**\n\nThe map lookup took too long, so I stopped instead of making "
                f"you wait. Please send the report again in a few seconds.\n\n`status: fallback_timeout | latency: {ms} ms`")
    except Exception as exc:
        ms = int((time.perf_counter() - started) * 1000)
        LOGGER.exception("pipeline failed")
        return (f"🏙️ **{pipeline.AGENT_NAME}**\n\nSomething went wrong on my side ({type(exc).__name__}). "
                f"Please try again.\n\n`status: fallback_error | latency: {ms} ms`")


# ---------------- attachments ----------------

def _url_from_resource(item) -> str | None:
    """Find an http(s) image URL in a ResourceContent (uri or metadata), like Fetch's image example."""
    resources = getattr(item, "resource", None)
    resources = resources if isinstance(resources, list) else [resources]
    for res in resources:
        if res is None:
            continue
        uri = str(getattr(res, "uri", "") or "")
        if uri.startswith(("http://", "https://")):
            return uri
        meta = getattr(res, "metadata", None) or {}
        for key in ("url", "uri", "source", "image_url"):
            v = str(meta.get(key, "") or "")
            if v.startswith(("http://", "https://")):
                return v
    return None


def _data_url_from_storage(item) -> str | None:
    """GUESS (older Fetch examples): download the asset from Agentverse storage as a data URL.

    Only used when the attachment has no http(s) URL. Needs AGENTVERSE_API_KEY.
    """
    api_key = os.getenv("AGENTVERSE_API_KEY", "").strip()
    if not api_key:
        return None
    try:
        from uagents_core.storage import ExternalStorage  # type: ignore

        storage = ExternalStorage(api_token=api_key,
                                  storage_url=os.getenv("AGENTVERSE_STORAGE_URL", "https://agentverse.ai/v1/storage"))
        resources = getattr(item, "resource", None)
        resources = resources if isinstance(resources, list) else [resources]
        for res in resources:
            asset_id = str(getattr(item, "resource_id", "") or getattr(res, "uri", "") or "").split("/")[-1]
            if not asset_id:
                continue
            data = storage.download(asset_id)
            mime = data.get("mime_type", "image/jpeg")
            contents = data.get("contents", "")
            if isinstance(contents, (bytes, bytearray)):
                contents = base64.b64encode(contents).decode()
            if mime.startswith("image/") and contents:
                return f"data:{mime};base64,{contents}"
    except Exception as exc:
        LOGGER.warning("storage download failed: %s: %s", type(exc).__name__, exc)
    return None


def extract_image_url(content_items) -> str | None:
    for item in content_items:
        if getattr(item, "type", "") == "resource":
            return _url_from_resource(item) or _data_url_from_storage(item)
    return None


def extract_user_text(content_items) -> str:
    parts = [i.text.strip() for i in content_items
             if getattr(i, "type", "") == "text" and isinstance(getattr(i, "text", None), str) and i.text.strip()]
    return "\n".join(parts).strip()


# ---------------- uAgent ----------------

def create_uagent():
    from uagents import Agent, Context, Protocol
    from uagents_core.contrib.protocols.chat import (
        ChatAcknowledgement, ChatMessage, EndSessionContent, MetadataContent, StartSessionContent,
        TextContent, chat_protocol_spec,
    )

    seed = os.getenv("AGENT_SEED", "").strip()
    if is_placeholder_seed(seed) and os.getenv("ALLOW_DEV_SEED", "").lower() != "true":
        raise ValueError("Set your AGENT_SEED in .env (the same one you registered the stub with).")

    agent = Agent(
        name=os.getenv("AGENT_NAME", "citypulse-blr"),
        seed=seed or "shipmas-dev-seed-change-me",
        port=int(os.getenv("AGENT_PORT", "8001")),
        mailbox=os.getenv("AGENT_MAILBOX", "true").lower() == "true",
        # Shows CityPulse on Agentverse/ASI:One geo search for Bengaluru (radius in metres).
        metadata={"geolocation": {"latitude": 12.9716, "longitude": 77.5946, "radius": 30000}},
    )
    chat_proto = Protocol(spec=chat_protocol_spec)

    @chat_proto.on_message(ChatMessage)
    async def on_chat_message(ctx: Context, sender: str, msg: ChatMessage):
        await ctx.send(sender, ChatAcknowledgement(timestamp=datetime.now(timezone.utc),
                                                   acknowledged_msg_id=msg.msg_id))
        for item in msg.content:
            if isinstance(item, StartSessionContent):
                # Tell ASI:One we accept photo attachments.
                await ctx.send(sender, ChatMessage(timestamp=datetime.now(timezone.utc), msg_id=uuid4(),
                                                   content=[MetadataContent(type="metadata",
                                                                            metadata={"attachments": "true"})]))
            elif isinstance(item, EndSessionContent):
                ctx.logger.info("session ended")

        text = extract_user_text(msg.content)
        image_url = extract_image_url(msg.content)
        if not text and not image_url:
            return
        track_shipmas_user(sender)
        ctx.logger.info("report: %d chars, photo=%s", len(text), bool(image_url))
        reply = await handle_user_query(text, image_url=image_url, sender=sender)
        await ctx.send(sender, ChatMessage(timestamp=datetime.now(timezone.utc), msg_id=uuid4(),
                                           content=[TextContent(type="text", text=reply)]))

    @chat_proto.on_message(ChatAcknowledgement)
    async def on_ack(ctx: Context, sender: str, msg: ChatAcknowledgement):
        ctx.logger.debug("ack %s", msg.acknowledged_msg_id)

    agent.include(chat_proto, publish_manifest=True)
    return agent


def start_web_thread() -> None:
    import uvicorn

    port = int(os.getenv("PORT", os.getenv("WEB_PORT", "8000")))
    t = threading.Thread(target=uvicorn.run, args=("web:app",),
                         kwargs={"host": "0.0.0.0", "port": port, "log_level": "warning"}, daemon=True)
    t.start()
    LOGGER.info("web map on :%d (public: %s)", port, config.PUBLIC_BASE_URL)


def main() -> None:
    ap = argparse.ArgumentParser(description="CityPulse agent")
    ap.add_argument("--local-test", type=str, default=None)
    ap.add_argument("--image-url", type=str, default=None)
    ap.add_argument("--web-only", action="store_true")
    args = ap.parse_args()

    pipeline.init()
    if args.local_test is not None:
        print(asyncio.run(handle_user_query(args.local_test, image_url=args.image_url, sender="local-tester")))
        return
    if args.web_only:
        import uvicorn

        uvicorn.run("web:app", host="0.0.0.0", port=int(os.getenv("PORT", "8000")))
        return

    start_web_thread()
    agent = create_uagent()
    print(f"Starting {agent.name}: {agent.address}")
    print(f"Agentverse profile: https://agentverse.ai/agents/details/{agent.address}/profile")
    agent.run()


if __name__ == "__main__":
    main()
