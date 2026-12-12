"""
CityPulse (hosted on Agentverse): paste this whole file into the hosted agent's agent.py.

It is a thin relay. All the work (photo reading, map pin, ward, duplicate merge, priority,
complaint, map picture) runs on the CityPulse web service on Render, the same backend and
database as the mailbox agent @citypulse-blr, so reports from both agents merge.

Agent Secret to add on Agentverse (Agent page -> Secrets):
    CITYPULSE_AGENT_KEY = the same value as CITYPULSE_AGENT_KEY on Render
Optional secret:
    CITYPULSE_BACKEND = https://citypulse-hk4q.onrender.com   (default below)
"""

import os
from datetime import datetime, timezone
from uuid import uuid4

import httpx
from uagents import Context, Protocol
from uagents_core.contrib.protocols.chat import (
    ChatAcknowledgement,
    ChatMessage,
    EndSessionContent,
    MetadataContent,
    ResourceContent,
    StartSessionContent,
    TextContent,
    chat_protocol_spec,
)

DEFAULT_BACKEND = "https://citypulse-hk4q.onrender.com"
TIMEOUT_SECONDS = 17  # judges expect a reply within ~20 s


def _secret(name: str, default: str = "") -> str:
    # GUESS: Agentverse exposes secrets either as globals named like the secret or as env vars.
    value = globals().get(name)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return (os.getenv(name) or default).strip()


def _now():
    return datetime.now(timezone.utc)


def _text_message(text: str) -> ChatMessage:
    return ChatMessage(timestamp=_now(), msg_id=uuid4(),
                       content=[TextContent(type="text", text=text), EndSessionContent(type="end-session")])


def _image_url(item) -> str | None:
    """http(s) URL of an attached photo, from the resource uri or its metadata."""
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
            value = str(meta.get(key, "") or "")
            if value.startswith(("http://", "https://")):
                return value
    return None


chat_proto = Protocol(spec=chat_protocol_spec)


@chat_proto.on_message(ChatMessage)
async def on_chat(ctx: Context, sender: str, msg: ChatMessage):
    await ctx.send(sender, ChatAcknowledgement(timestamp=_now(), acknowledged_msg_id=msg.msg_id))

    texts, image = [], None
    for item in msg.content:
        if isinstance(item, StartSessionContent):
            # Tell ASI:One this agent accepts photos.
            await ctx.send(sender, ChatMessage(timestamp=_now(), msg_id=uuid4(), content=[
                MetadataContent(type="metadata", metadata={"attachments": "true"})]))
        elif isinstance(item, TextContent) and item.text.strip():
            texts.append(item.text.strip())
        elif isinstance(item, ResourceContent) and image is None:
            image = _image_url(item)
    text = "\n".join(texts)
    if not text and not image:
        return

    key = _secret("CITYPULSE_AGENT_KEY")
    backend = _secret("CITYPULSE_BACKEND", DEFAULT_BACKEND).rstrip("/")
    if not key:
        await ctx.send(sender, _text_message("🏙️ **CityPulse**\n\nThis agent isn't configured yet (missing key)."))
        return

    try:
        async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS) as client:
            r = await client.post(f"{backend}/api/agent-chat",
                                  headers={"X-CityPulse-Key": key},
                                  json={"text": text, "image_url": image, "sender": sender})
        r.raise_for_status()
        reply = (r.json() or {}).get("reply") or ""
    except httpx.TimeoutException:
        reply = ("🏙️ **CityPulse**\n\nCityPulse is waking up. Please send your report again in about 30 seconds.")
    except Exception as exc:
        ctx.logger.error(f"backend call failed: {type(exc).__name__}: {exc}")
        reply = "🏙️ **CityPulse**\n\nSomething went wrong on my side. Please try again in a minute."

    if reply:
        await ctx.send(sender, _text_message(reply))


@chat_proto.on_message(ChatAcknowledgement)
async def on_ack(ctx: Context, sender: str, msg: ChatAcknowledgement):
    pass


agent.include(chat_proto, publish_manifest=True)  # noqa: F821  (`agent` is provided by Agentverse)
