import logging

logging.basicConfig(level=logging.INFO)


import asyncio
import json

from aiogram.types import Update

# Create a single, persistent event loop and set it as default
_loop = asyncio.new_event_loop()
asyncio.set_event_loop(_loop)  # do NOT close this loop

from main import bot, dp


def handler(event, context):
    # event['body'] is raw request body when invoked over HTTPS
    body_text = event.get("body") or "{}"
    body = json.loads(body_text)
    # Optional: validate header via context/request if routed through API Gateway with a header map
    update = Update.model_validate(body, context={"bot": bot})
    _loop.run_until_complete(dp.feed_update(bot, update))
    return {"statusCode": 200, "headers": {"Content-Type": "application/json"}, "body": json.dumps({"ok": True})}
