#!/usr/bin/env python3
"""Offline stand-in for `codex app-server`: speaks the same stdio protocol and 'draws' a test image.

FAKE_CODEX_MODE: ok (default) | fail (turn fails) | noimage (completes without an image) | apikey (not ChatGPT)
FAKE_CODEX_LOG: optional file receiving each request as a JSON line.
"""
import json
import os
import sys

from PIL import Image, ImageDraw

mode = os.environ.get("FAKE_CODEX_MODE", "ok")
log = os.environ.get("FAKE_CODEX_LOG")
threads = {}


def send(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


for line in sys.stdin:
    try:
        msg = json.loads(line)
    except ValueError:
        continue
    if log:
        with open(log, "a") as fh:
            fh.write(json.dumps(msg) + "\n")
    method, mid, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
    if method == "initialize":
        send({"id": mid, "result": {"userAgent": "fake"}})
    elif method == "account/read":
        send({"id": mid, "result": {"account": {"type": "apiKey" if mode == "apikey" else "chatgpt", "planType": "pro"}}})
    elif method == "modelProvider/capabilities/read":
        send({"id": mid, "result": {"imageGeneration": True}})
    elif method == "model/list":
        send({"id": mid, "result": {"data": [{"id": "gpt-6.1-sol"}, {"id": "gpt-6-astra"}]}})
    elif method == "thread/start":
        tid = f"thr_{len(threads) + 1}"
        threads[tid] = params.get("cwd", ".")
        send({"id": mid, "result": {"thread": {"id": tid}}})
    elif method == "turn/start":
        tid = params["threadId"]
        send({"id": mid, "result": {"turn": {"id": "turn_1"}}})
        send({"method": "item/started", "params": {"item": {"type": "imageGeneration"}}})
        if mode == "fail":
            send({"method": "turn/completed", "params": {"turn": {"status": "failed", "error": {"message": "fake failure"}}}})
            continue
        if mode != "noimage":
            # A figure on a flat green key background, like a model that ignored transparency.
            img = Image.new("RGB", (1536, 1024), (0, 255, 0))
            d = ImageDraw.Draw(img)
            d.ellipse((700, 200, 840, 340), fill=(240, 200, 170), outline=(20, 20, 20), width=6)
            d.rectangle((690, 340, 850, 700), fill=(40, 60, 140), outline=(20, 20, 20), width=6)
            path = os.path.join(threads[tid], "fake.png")
            img.save(path)
            send({"method": "item/agentMessage/delta", "params": {"delta": "Here is the drawing."}})
            send({"method": "item/completed", "params": {"item": {"type": "imageGeneration", "savedPath": path,
                                                                  "revisedPrompt": "fake revised prompt"}}})
        send({"method": "turn/completed", "params": {"turn": {"status": "completed"}}})
    elif method == "turn/interrupt":
        send({"id": mid, "result": {}})
    elif mid is not None:
        send({"id": mid, "error": {"code": -32601, "message": f"fake: {method} not implemented"}})
