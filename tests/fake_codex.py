#!/usr/bin/env python3
"""Offline stand-in for `codex app-server`: speaks the same stdio protocol and 'draws' a test image.

FAKE_CODEX_MODE: ok (default) | fail (turn fails) | noimage (completes without an image) | apikey (not ChatGPT)
FAKE_CODEX_LOG: optional file receiving each request as a JSON line.
FAKE_EDIT_SHIFT: "dx,dy" (default "3,2"), how far a region edit's answer drifts from its crop, like a real model's.
"""
import json
import os
import re
import sys

import numpy as np

from PIL import Image, ImageDraw

mode = os.environ.get("FAKE_CODEX_MODE", "ok")


def trace(guide_path):
    """'Draw' the character over the pose guide's mannequin, 15% too big and off-center, the way a real image model
    drifts, on a flat green background on the guide's canvas."""
    g = np.asarray(Image.open(guide_path).convert("RGB")).astype(np.int32)
    sat = g.max(axis=2) - g.min(axis=2)
    figure = (sat > 40) | (g.mean(axis=2) < 170)  # blue/red limbs and the darker gray torso, not the pale floor grid
    h, w = figure.shape
    out = Image.new("RGB", (w, h), (0, 255, 0))
    body = Image.new("RGB", (w, h), (226, 170, 140))
    mask = Image.fromarray((figure * 255).astype(np.uint8))
    ys, xs = np.nonzero(figure)
    if len(xs):
        cx, bottom = xs.mean(), ys.max()
        s = 1.15
        data = (1 / s, 0, cx - cx / s - 9 / s, 0, 1 / s, bottom - bottom / s - 14 / s)
        mask = mask.transform((w, h), Image.AFFINE, data, resample=Image.BILINEAR)
    out.paste(body, (0, 0), mask)
    return out


def edit(crop_path, mask_path):
    """'Redraw' the marked part of an edit crop: the same picture, drifted a few pixels the way a real model's answer is, with
    the area the mask marks painted a solid red."""
    crop = Image.open(crop_path).convert("RGB")
    mask = Image.open(mask_path).convert("L").resize(crop.size)
    out = crop.copy()
    out.paste(Image.new("RGB", crop.size, (200, 40, 40)), (0, 0), mask.point(lambda v: 255 if v > 127 else 0))
    dx, dy = (int(v) for v in os.environ.get("FAKE_EDIT_SHIFT", "3,2").split(","))
    moved = Image.new("RGB", crop.size, (0, 255, 0))
    moved.paste(out, (dx, dy))
    return moved


log = os.environ.get("FAKE_CODEX_LOG")
threads = {}
if os.environ.get("FAKE_CODEX_ARGV"):  # tests check how workers are started
    with open(os.environ["FAKE_CODEX_ARGV"], "w") as fh:
        json.dump(sys.argv[1:], fh)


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
            inputs = params.get("input") or []
            text = " ".join(i.get("text", "") for i in inputs if i.get("type") == "text")
            images = [i["path"] for i in inputs if i.get("type") == "localImage"]
            m = re.search(r"Image (\d+): POSE GUIDE", text)
            e = re.search(r"Image (\d+): EDIT CROP", text)
            k = re.search(r"Image (\d+): MASK of the edit", text)
            if e and k:
                img = edit(images[int(e.group(1)) - 1], images[int(k.group(1)) - 1])
            elif m and int(m.group(1)) <= len(images):
                img = trace(images[int(m.group(1)) - 1])
            else:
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
