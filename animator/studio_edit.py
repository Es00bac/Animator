"""Reviewing in the shot (docs/design.md "Reviewing in the shot"): the studio's side of judging a drawing where it sits.

* `candidates(shot_id)`: the drawings waiting for review, each with the place it will have once approved and what it would replace.
* `request_edit` / `freeze_edit` / `finish_edit`: marking one part of a drawing and asking the image model to change only that.
  The model has no mask parameter, so the studio enforces "leave the rest alone" itself (regions.py): it hands the model a crop, then
  scales the answer to the crop, aligns it to the drawing and pastes it in under a feathered copy of the mark.
* `fix_region`: two fixes that need no model (recolour the part from the character's sheet; take the part from another drawing).
* `set_placement`: where a drawing sits in the shot, moved or resized by hand.
* `note_job`: the words the person said were wrong, kept on the job.
* `_freeze_face` / `finish_part`: a mouth or eyes drawing is the same edit of the head drawing it sits on, with a mark the studio makes
  from the rig; what is kept is the picture under the feathered mark, which is laid over that drawing (docs/design.md "Face layers").

An edit is a job of type "edit" with the drawing's review class, so the review policy and the person's role decide who approves it
exactly as for any drawing. It never touches the drawing until it is approved (`approve` calls `_approve_edit`).
"""

import io

import numpy as np
from PIL import Image

from . import context as strategies, faces, framing, imaging, model, outdated as od, prompts, regions, rig, timing
from .errors import Forbidden, NotFound, StudioError
from .store import now

EDITABLE = ("key", "inbetween", "edit")   # the jobs whose result is a drawing
PRIORITY = -1                             # an edit is asked for while the person waits: it goes ahead of the queue
MAX_WORDS = 2000
MAX_IMAGES = 16                           # (the same cap as a drawing job: studio.MAX_IMAGES)


def _png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "PNG", compress_level=1)
    return buf.getvalue()


class EditMixin:
    # ---- Where a drawing sits, and what is waiting ------------------------------------------------------------------------------
    def job_placement(self, job: dict):
        """The window [x, y, w, h] of the shot frame a job's drawing will have once approved (what `approve` stores), or None."""
        from . import compose

        shot = self.shot(job["shot_id"]) if job.get("shot_id") else {}
        return compose.job_placement(job, shot.get("width", 1920), shot.get("height", 1080))

    def candidates(self, shot_id: str) -> list:
        """The drawings and background plates of a shot waiting for review: [{job_id, type, mode, drawing_id, layer_id, frame, origin, blob,
        placement, title, who, attempt, review_class, since, base, note, feedback, from_frame, face, made_for}], in frame order. `base` is the
        picture this one would replace ({blob, placement, label}: the approved drawing, or what an edit was made from) or None. `face`,
        `made_for`: what a mouth or eyes drawing shows and the frame it is for, which the compositor glues it by. A plate (type background)
        has no drawing: its layer, its `projection` (a camera-mapped plate) and `who` the layer's name; its `base` is the layer's picture
        now. The interface shows each one in place."""
        from . import compose

        shot = self.shot(shot_id)
        order = {l["id"]: i for i, l in enumerate(shot["layers"])}
        out = []
        for j in self.store.list("jobs", shot_id=shot_id, status="review"):
            blob = (j.get("result") or {}).get("blob")
            if j["type"] == "background" and blob and j.get("layer_id") in order:   # a plate: shown on its layer, as approving it would
                layer = shot["layers"][order[j["layer_id"]]]
                fz, ev = j.get("frozen") or {}, next((e for e in reversed(j.get("events") or []) if e.get("status") == "review"), None)
                out.append({"job_id": j["id"], "type": "background", "mode": None, "from_frame": None, "drawing_id": None, "layer_id": j["layer_id"],
                            "frame": j.get("frame"), "origin": None, "blob": blob, "placement": fz.get("placement"), "projection": fz.get("projection"),
                            "title": j.get("title"), "who": layer["name"], "attempt": j.get("attempt", 1), "review_class": j.get("review_class"),
                            "since": (ev or {}).get("ts") or j.get("updated"),
                            "base": {"blob": layer["blob"], "placement": layer.get("placement"), "projection": layer.get("projection"),
                                     "label": "the current background"} if layer.get("blob") else None,
                            "note": (j.get("request") or {}).get("note") or "", "feedback": j.get("feedback") or [], "by": j.get("requested_by"),
                            "face": None, "made_for": None})
                continue
            if j["type"] not in EDITABLE or not j.get("drawing_id") or not blob or j.get("layer_id") not in order:
                continue
            d = self.store.get("drawings", j["drawing_id"])
            if not d:
                continue
            req = j.get("request") or {}
            member = next((c for c in shot["cast"] if c["layer_id"] == j["layer_id"]), None)
            base = None
            if j["type"] == "edit":
                b = req.get("base") or {}
                base = {"blob": b.get("blob"), "placement": b.get("placement"), "label": "before the edit"}
            elif d.get("blob") and d["blob"] != blob:
                base = {"blob": d["blob"], "placement": d.get("placement"), "label": "the current drawing"}
            ev = next((e for e in reversed(j.get("events") or []) if e.get("status") == "review"), None)
            fz = j.get("frozen") or {}
            face, made_for = (fz["face"], j.get("frame")) if fz.get("face") else (d.get("face"), d.get("made_for"))   # (an edit is what its drawing was made for)
            out.append({"job_id": j["id"], "type": j["type"], "mode": req.get("mode") if j["type"] == "edit" else None,
                        "from_frame": req.get("from_frame") if j["type"] == "edit" else None,
                        "drawing_id": d["id"], "layer_id": j["layer_id"], "frame": j.get("frame"),
                        "origin": (req.get("base") or {}).get("origin") if j["type"] == "edit" else d.get("origin"),
                        "blob": blob, "placement": compose.job_placement(j, shot["width"], shot["height"]), "title": j.get("title"),
                        "who": member["name"] if member else None, "attempt": j.get("attempt", 1),
                        "review_class": j.get("review_class"), "since": (ev or {}).get("ts") or j.get("updated"),
                        "base": base, "note": req.get("note") or "", "feedback": j.get("feedback") or [],
                        "by": j.get("requested_by"), "face": face, "made_for": made_for})
        return sorted(out, key=lambda c: (c["frame"] if c["frame"] is not None else -1, order[c["layer_id"]], c["since"] or 0))

    # ---- The words the person said were wrong -------------------------------------------------------------------------------------
    def note_job(self, job_id: str, text: str, action: str = "other", by: str = "user") -> dict:
        """Keep what the person said is wrong with a drawing on its job ('edit', 'redraw', 'placement', 'director' or 'other' is what
        they chose to do about it), whatever happens next."""
        text = (text or "").strip()[:MAX_WORDS]
        if not text:
            raise StudioError("say what is wrong with it, in your own words")
        with self.lock:
            job = self._get("jobs", job_id)
            job.setdefault("feedback", []).append({"ts": now(), "by": by, "text": text, "action": action})
            self.store.put("jobs", job)
        self.bus.publish("job.feedback", f"Needs changes ({action}): {text[:120]}", by, job_id=job_id, shot_id=job.get("shot_id"))
        return job

    def drawn_by(self, job_id: str | None) -> str | None:
        """The job that asked for a drawing as it was before any edit of a part: an edit is made from the picture of an earlier job, and
        what drawing it again means (after the pose it was drawn for changed) is that job, not the edit repeated."""
        seen = set()
        while job_id and job_id not in seen:
            seen.add(job_id)
            job = self.store.get("jobs", job_id)
            base = ((job.get("request") or {}).get("base") or {}) if job and job.get("type") == "edit" else {}
            up = base.get("made_by") or base.get("job_id")
            if not up:
                break
            job_id = up
        return job_id

    # ---- Marking a part ---------------------------------------------------------------------------------------------------------------
    def _edit_base(self, job_id: str) -> dict:
        """What an edit of the drawing behind a job starts from: the result of a job in review, or the approved drawing. {blob,
        placement, job_id (the candidate it is the result of, if it is one), made_by (the job that made that picture), drawing_id,
        layer_id, shot_id, frame, review_class, origin, title}."""
        job = self._get("jobs", job_id)
        if job["type"] not in EDITABLE or not job.get("drawing_id"):
            raise StudioError("only a drawing can be edited by region")
        d = self._get("drawings", job["drawing_id"])
        if job["status"] == "review" and (job.get("result") or {}).get("blob"):
            blob, placement, src = job["result"]["blob"], self.job_placement(job), job["id"]
        elif job["status"] == "approved" and d.get("blob"):
            blob, placement, src = d["blob"], d.get("placement"), None
        else:
            raise StudioError(f"only a drawing waiting for review or an approved one can be edited by region (this job is {job['status']})")
        if not placement:
            with Image.open(self.store.blob_path(blob)) as im:
                shot = self.shot(job["shot_id"])
                placement = framing.cover_placement(shot["width"], shot["height"], im.width, im.height)
        origin = ((job.get("request") or {}).get("base") or {}).get("origin") if job["type"] == "edit" else d.get("origin")
        return {"blob": blob, "placement": list(placement), "job_id": src, "made_by": src or d.get("approved_job") or job["id"],
                "drawing_id": d["id"], "layer_id": job["layer_id"],
                "shot_id": job["shot_id"], "frame": job.get("frame"), "review_class": job.get("review_class") or "key",
                "origin": origin or "key", "title": job.get("title")}

    def _mask_of(self, region, base: dict) -> tuple:
        """(the mask of a region as a blob, the picture of it, how it is described) for an edit of `base`. The region is a rectangle or
        polygon in frame pixels, or {mask: blob} painted in the drawing's own pixels."""
        with Image.open(self.store.blob_path(base["blob"])) as im:
            size = im.size
        if isinstance(region, dict) and region.get("mask"):
            try:
                with Image.open(self.store.blob_path(str(region["mask"]))) as pic:
                    mask, said = regions.mask_from_picture(pic, size), {"mask": region["mask"]}
            except (OSError, ValueError):
                raise StudioError("that mask picture is not stored: upload it first (POST /api/blobs)") from None
        else:
            mask, said = regions.region_mask(region, size, base["placement"]), region
        mask = mask.point(lambda v: 255 if v > 127 else 0)
        box = regions.mask_box(mask)
        if box is None or (box[2] - box[0]) * (box[3] - box[1]) < 16:
            raise StudioError("the marked part is empty or outside the drawing: mark it on the picture")
        return self.store.put_blob_image(mask), mask, said

    def request_edit(self, job_id: str, region, note: str, by: str = "user") -> dict:
        """Queue an edit of one part of the drawing behind `job_id` (a job in review, or an approved one): the image model is asked to
        change only the marked part as `note` says; the studio pastes its answer back under the mark, so nothing else can change.
        It waits in review like any drawing and replaces nothing until it is approved."""
        note = (note or "").strip()[:MAX_WORDS]
        if not note:
            raise StudioError("say what should change in the marked part")
        base = self._edit_base(job_id)
        mask_blob, _mask, said = self._mask_of(region, base)
        shot = self.shot(base["shot_id"])
        layer = self._layer(shot, base["layer_id"])
        if not layer.get("cast_id"):
            raise StudioError("only a character's drawing can be edited by region")
        member = self._cast(shot, layer["cast_id"])
        request = {"note": note, "mode": "model", "region": said, "mask": mask_blob,
                   "base": {k: base[k] for k in ("blob", "placement", "job_id", "made_by", "origin")}}
        job = self._new_job("edit", by, request=request, review_class=base["review_class"], priority=PRIORITY,
                            title=f"{member['name']} · edit f{base['frame']}: {note[:48]}", shot_id=base["shot_id"],
                            layer_id=base["layer_id"], drawing_id=base["drawing_id"], frame=base["frame"])
        self._feedback_of(job_id, note, "edit", by)
        return job

    def _feedback_of(self, job_id: str, text: str, action: str, by: str):
        """Keep the words of an edit on the job it was made from, unless the same words were just kept there by the same person."""
        try:
            last = (self._get("jobs", job_id).get("feedback") or [None])[-1]
            if not (last and last["by"] == by and last["text"] == (text or "").strip()[:MAX_WORDS]):
                self.note_job(job_id, text, action, by)
        except (StudioError, NotFound):
            pass

    # ---- What the model is given ------------------------------------------------------------------------------------------------------------
    def freeze_edit(self, job: dict) -> dict:
        req = job.get("request") or {}
        b = req["base"]
        shot = self.shot(job["shot_id"])
        layer = self._layer(shot, job["layer_id"])
        member = self._cast(shot, layer["cast_id"])
        subject = self.asset(member["asset_id"])
        project = self.store.get("projects", shot["project_id"])
        style = self.style_of(shot, project)
        f = job["frame"]
        with Image.open(self.store.blob_path(b["blob"])) as im:
            base = im.convert("RGBA")
        with Image.open(self.store.blob_path(req["mask"])) as m:
            mask = m.convert("L")
        box = regions.mask_box(mask)
        if box is None:
            raise StudioError("the marked part is empty")
        win, canvas = regions.crop_window(box, base.size)
        key = subject.get("key_color", "#00ff00")
        rgb = imaging.hex_rgb(key)
        images, dropped = [], []

        def add(blob, label):
            if blob and self.store.has_blob(blob):
                if len(images) < MAX_IMAGES:
                    images.append({"blob": blob, "label": label})
                else:
                    dropped.append(label)

        k = min(1.0, 1536 / max(base.size))
        whole = regions.outlined(regions.flat(base, rgb), mask)
        if k < 1:
            whole = whole.resize((round(base.width * k), round(base.height * k)), Image.LANCZOS)
        self._add_crop(add, base, mask, win, canvas, rgb, subject["name"], f, "the approved drawing")
        add(self.store.put_blob_image(whole), "WHOLE DRAWING with the area to change outlined in magenta, for context only (never "
            "draw the outline): the edit crop is cut from it")
        for v in self._views_for_angle(subject, shot, member, f)[:3]:
            add((subject["views"][v].get("approved") or {}).get("blob"), f"Model sheet of {subject['name']}, {v.replace('_', ' ')} view — exact design to follow")
        for v, label in self._detail_sheets(subject, shot, member, f):
            add(subject["views"][v]["approved"]["blob"], label)
        if style:
            add((style["views"]["sample"].get("approved") or {}).get("blob"), "Art style reference (style only)")
        prompt = prompts.cel_edit(subject, shot, f, images, req.get("note", ""), size=canvas, project=project, style=style)
        frozen = {"prompt": prompt, "images": images, "size": list(canvas), "cutout": True, "key_color": key, "fit": "contain",
                  "edit": {"base": b["blob"], "placement": b["placement"], "mask": req["mask"], "window": win, "canvas": list(canvas),
                           "sigma": round(regions.sigma_for(win), 3), "image_size": list(base.size)}}
        if dropped:
            frozen["dropped"] = dropped
        return frozen

    def _add_crop(self, add, base: Image.Image, mask: Image.Image, win, canvas, rgb, name: str, f, cut_from: str):
        """Attach what every edit starts from: the crop of the drawing round the mark, on the flat key colour, and the mark's own
        picture over the same crop (white is the only area that may change)."""
        crop = regions.crop(base, win).resize(canvas, Image.LANCZOS)
        cmask = mask.crop((win[0], win[1], win[0] + win[2], win[1] + win[3])).resize(canvas, Image.BILINEAR)
        put = self.store.put_blob_image
        add(put(regions.flat(crop, rgb)), f"EDIT CROP of {name}, frame {f}: the exact picture to edit, cut from {cut_from}, on the "
            "flat key colour. Give back this same canvas with only the white area of the mask changed")
        add(put(cmask.convert("RGB")), "MASK of the edit, for reading only (never draw it): white is the only area to change, black "
            "must stay exactly as it is in the edit crop")

    # ---- Face parts: a mouth or eyes drawing is an edit of the head drawing it sits on ---------------------------------------------------------
    def _freeze_face(self, job: dict, shot: dict, project, images: list, add) -> dict:
        """What a mouth or eyes drawing is given (docs/design.md "Face layers"): it edits the approved drawing of the base layer (the head
        layer's, else the whole figure's) that shows at its frame, in that drawing's own pixels. The mark is the part's region of the
        face (rig.face_view) at the frame of that drawing, laid on it through its placement; the crop is a box round the mark
        (regions.crop_window); the pictures are the crop, the mark and the mouth shapes or expressions sheet the frame needs (when the
        strategy gives it): never the mannequin, because the drawing's own features are where they are. The result is the picture
        under the feathered mark (`finish_part`)."""
        layer = self._layer(shot, job["layer_id"])
        member = self._cast(shot, layer["cast_id"])
        subject = self.asset(member["asset_id"])
        style = self.style_of(shot, project)
        part, f, step = layer["part"], job["frame"], faces.step_of(layer)
        ctx = strategies.of(project)   # (animator/context.py)
        W, H = shot["width"], shot["height"]
        state = faces.state(shot, member, part, f, step)
        feature = "mouth" if part == "mouth" else "eyes and brows"
        base = faces.base_layer(shot, layer)
        kind = "head" if base and base.get("part") == "head" else "whole-figure"
        have = sorted((d for d in self.drawings(shot["id"], base["id"]) if d.get("blob")), key=lambda d: d["frame"]) if base else []
        if not have:
            raise StudioError(f"{member['name']}'s {kind} drawing has no approved picture yet: the {feature} are cut from it")
        at = timing.exposure([d["frame"] for d in have], f, base.get("cycle"))
        under = next(d for d in have if d["frame"] == (have[0]["frame"] if at is None else at))   # the drawing that shows at f
        with Image.open(self.store.blob_path(under["blob"])) as im:
            pic = im.convert("RGBA")
        rect = [float(v) for v in (under.get("placement") or framing.cover_placement(W, H, pic.width, pic.height))]
        view = rig.face_at(shot, member, part, under["frame"], W, H)   # where the rig has the face in the frame of that drawing
        if not view or not view["region"]:
            raise StudioError(f"{member['name']}'s {feature} are not in front of the staging camera at frame {under['frame']}")
        mask = regions.region_mask(view["region"], pic.size, rect).point(lambda v: 255 if v > 127 else 0)
        box = regions.mask_box(mask)
        if box is None or (box[2] - box[0]) * (box[3] - box[1]) < 16:
            raise StudioError(f"{member['name']}'s {feature} are outside their {kind} drawing at frame {under['frame']}")
        win, canvas = regions.crop_window(box, pic.size)
        key = subject.get("key_color", "#00ff00")
        self._add_crop(add, pic, mask, win, canvas, imaging.hex_rgb(key), subject["name"], f,
                       f"the approved {kind} drawing of frame {under['frame']}")
        views = subject.get("views") or {}
        if part == "mouth" and (views.get("mouths") or {}).get("approved") and ctx.uses("detail_sheets"):
            add(views["mouths"]["approved"]["blob"], f"MOUTH SHAPES of {subject['name']} (labeled): this frame's mouth is "
                f"“{state['shape']}”: draw exactly that shape")
        if (part == "eyes" or state["expression"]) and (views.get("expressions") or {}).get("approved") and ctx.uses("detail_sheets"):
            ex = f"This frame's expression: {state['expression']}" if state["expression"] else "Calm eyes and brows for this frame"
            add(views["expressions"]["approved"]["blob"], f"EXPRESSION SHEET of {subject['name']}: how this face looks in each "
                f"expression. {ex}")
        prompt = prompts.face_edit(subject, shot, f, images, part=part, state=state, project=project, style=style, size=canvas,
                                   direction=job["request"].get("direction", ""), note=job["request"].get("note", ""))
        return {"prompt": prompt, "images": images, "size": list(canvas), "cutout": True, "key_color": key, "fit": "contain",
                "placement": rect, "context": ctx.name, "face": faces.record(shot, member, part, f, step, on=under["frame"]),
                "edit": {"base": under["blob"], "placement": rect, "mask": self.store.put_blob_image(mask), "window": win,
                         "canvas": list(canvas), "image_size": list(pic.size),
                         "sigma": round(regions.sigma_for(win, regions.FACE_FEATHER, regions.FACE_SIGMA_MAX), 3)},
                "made_from": od.made_from_drawing(member, f, under)}

    # ---- What comes back --------------------------------------------------------------------------------------------------------------------
    def finish_edit(self, frozen: dict, piece: Image.Image) -> tuple:
        """(the drawing with the model's answer pasted in, what to store on the result): `piece` is the model's picture at the canvas
        size it was asked for. It is scaled to the crop, aligned to the drawing (a small whole-pixel shift, judged on the unmarked
        pixels around the mark) and pasted in under the feathered mark; everything outside the feather is the drawing's own bytes."""
        e = frozen["edit"]
        base, mask, full, ok, align, raw = self._laid_answer(frozen, piece)
        out, band = regions.composite(base, full, mask, e["sigma"], ok)
        return out, {"placement": e["placement"], "edit": {"raw_blob": raw, "align": align, "band": band,
                                                           "window": e["window"], "sigma": e["sigma"], "base": e["base"], "mask": e["mask"]}}

    def finish_part(self, frozen: dict, piece: Image.Image) -> tuple:
        """(the part's picture, what to store on the result): `piece` is the model's answer at the canvas size it was asked for. As in
        `finish_edit` it is scaled to the crop and aligned to the drawing; what is kept is only the picture under the feathered mark,
        whose weight is the picture's alpha (`regions.cutout`): the picture is as large as the drawing it is cut from, in its pixels,
        with its placement. Laid over that drawing, everything farther from the mark than the feather reaches is the drawing's own,
        byte for byte."""
        e = frozen["edit"]
        _base, mask, full, ok, align, raw = self._laid_answer(frozen, piece)
        out, band = regions.cutout(full, mask, e["sigma"], ok)
        return out, {"placement": e["placement"], "edit": {"raw_blob": raw, "align": align, "band": band, "window": e["window"],
                                                           "sigma": e["sigma"], "base": e["base"], "mask": e["mask"]}}

    def _laid_answer(self, frozen: dict, piece: Image.Image) -> tuple:
        """The model's answer laid on the drawing it edits: (the drawing, its mark, the answer on a canvas the drawing's size, where that
        has pixels at all (0..1), what the alignment found, the answer as the crop sees it as a blob). `piece` is scaled to the crop and
        moved by a small whole-pixel shift, judged on the unmarked pixels round the mark (`regions.align`)."""
        e = frozen["edit"]
        with Image.open(self.store.blob_path(e["base"])) as im:
            base = im.convert("RGBA")
        with Image.open(self.store.blob_path(e["mask"])) as m:
            mask = m.convert("L")
        win = e["window"]
        x, y, w, h = win
        piece = piece.convert("RGBA").resize((w, h), Image.LANCZOS)
        crop, cmask = regions.crop(base, win), mask.crop((x, y, x + w, y + h))
        dx, dy, info = regions.align(piece, crop, cmask)
        moved, valid = regions.shifted(piece, dx, dy)
        full, ok = regions.paste_back(moved, win, base.size, valid)
        return base, mask, full, ok, {"dx": dx, "dy": dy, **info}, self.store.put_blob_image(piece)

    # ---- Fixes that need no model ------------------------------------------------------------------------------------------------------
    def fix_region(self, job_id: str, kind: str, region, by: str = "user", from_frame=None, note: str = "") -> dict:
        """A fix of the marked part made at once by the studio, with no image model: kind 'colors' moves the part's colours to the nearest
        colours of the character's approved sheet (line art is left alone), 'take' copies the part from the approved drawing of the same
        layer at `from_frame`, lined up by where both sit in the shot. The result waits in review like any drawing."""
        if kind not in ("colors", "take"):
            raise StudioError("kind is 'colors' (match the character sheet) or 'take' (copy the part from another frame)")
        base = self._edit_base(job_id)
        mask_blob, mask, said = self._mask_of(region, base)
        shot = self.shot(base["shot_id"])
        layer = self._layer(shot, base["layer_id"])
        member = self._cast(shot, layer["cast_id"]) if layer.get("cast_id") else None
        if member is None:
            raise StudioError("only a character's drawing can be fixed by region")
        with Image.open(self.store.blob_path(base["blob"])) as im:
            img = im.convert("RGBA")
        box = regions.mask_box(mask)
        win, _canvas = regions.crop_window(box, img.size)
        extra = {}
        if kind == "colors":
            subject = self.asset(member["asset_id"])
            hero = model.view_keys(subject["kind"])[0]
            blob = ((subject["views"].get(hero) or {}).get("approved") or {}).get("blob")
            if not blob:
                raise StudioError(f"{subject['name']} has no approved {hero.replace('_', ' ')} view to take the colours from")
            with Image.open(self.store.blob_path(blob)) as sheet:
                pal = regions.palette(sheet)
            new, changed = regions.match_colors(img, mask, pal)
            if not changed:
                raise StudioError("the colours of that part already match the character sheet")
            full, ok = new, None
            what, extra = f"match the colours to {subject['name']}'s {hero.replace('_', ' ')} view", {"colors": changed}
        else:
            if from_frame is None:
                raise StudioError("say which frame to take the part from (from_frame)")
            src = self._drawing_at(base["shot_id"], base["layer_id"], int(from_frame))
            if not src or not src.get("blob"):
                raise StudioError(f"there is no approved drawing of this layer at frame {from_frame}")
            if src["id"] == base["drawing_id"]:
                raise StudioError("take the part from a different frame")
            with Image.open(self.store.blob_path(src["blob"])) as im:
                simg = im.convert("RGBA")
            rect = src.get("placement") or framing.cover_placement(shot["width"], shot["height"], simg.width, simg.height)
            placed = framing.place_into(simg, rect, base["placement"], img.size)   # the other drawing on this one's canvas, by where both sit
            x, y, w, h = win
            dx, dy, info = regions.align(regions.crop(placed, win), regions.crop(img, win), mask.crop((x, y, x + w, y + h)),
                                         reach=max(3, round(0.06 * max(w, h))))
            moved, valid = regions.shifted(placed, dx, dy)
            full, ok = moved, valid
            what, extra = f"take the part from frame {int(from_frame)}", {"from_frame": int(from_frame), "align": {"dx": dx, "dy": dy, **info}}
        out, band = regions.composite(img, full, mask, regions.sigma_for(win), ok)
        if band is None or (np.asarray(img) == np.asarray(out)).all():
            raise StudioError("that changes nothing in the marked part")
        words = (note or "").strip()[:MAX_WORDS] or what
        request = {"note": words, "mode": kind, "region": said, "mask": mask_blob,
                   "base": {k: base[k] for k in ("blob", "placement", "job_id", "origin")},
                   **({"from_frame": int(from_frame)} if kind == "take" else {})}
        result = {"blob": self.store.put_blob_image(out), "placement": base["placement"],
                  "edit": {"band": band, "window": win, "base": base["blob"], "mask": mask_blob, **extra}}
        frozen = {"prompt": "", "images": [], "size": None, "cutout": True, "note": f"Made by the studio with no image model: {what}.",
                  "edit": {"base": base["blob"], "placement": base["placement"], "mask": mask_blob, "window": win}}
        job = self._new_job("edit", by, request=request, review_class=base["review_class"], priority=PRIORITY, status="review",
                            title=f"{member['name']} · fix f{base['frame']}: {what}", shot_id=base["shot_id"], layer_id=base["layer_id"],
                            drawing_id=base["drawing_id"], frame=base["frame"], frozen=frozen, result=result, worker="studio")
        self.set_job(job, "review", by, f"Ready for review: {job['title']}")
        self._feedback_of(job_id, words, kind, by)
        if self.settings()["review_policy"].get(job.get("review_class") or "key", "human") == "auto":
            self.approve(job["id"], by="auto", note="auto-approved by policy")
        return self._get("jobs", job["id"])

    # ---- Where a drawing sits ----------------------------------------------------------------------------------------------------------------
    def set_placement(self, placement, job_id: str | None = None, drawing_id: str | None = None, by: str = "user") -> dict:
        """Move or resize a drawing in the shot: `placement` [x, y, w, h] is its window of the shot frame. For a drawing waiting for
        review (job_id) it is stored on the result and used when it is approved; for an approved one (drawing_id) it is its new place,
        the old one kept in its history. Either is the decision the review policy gives to whoever approves that class of drawing."""
        try:
            x, y, w, h = (float(v) for v in placement)
        except (TypeError, ValueError):
            raise StudioError("placement is [x, y, w, h], the drawing's window of the shot frame in pixels") from None
        if not all(abs(v) < 1e6 for v in (x, y, w, h)) or w <= 0 or h <= 0:
            raise StudioError("placement is [x, y, w, h] with a positive width and height")
        rect = [round(x, 2), round(y, 2), round(w, 2), round(h, 2)]
        policy = self.settings()["review_policy"]
        if job_id:
            with self.lock:
                job = self._get("jobs", job_id)
                if job["status"] != "review" or job["type"] not in EDITABLE:
                    raise StudioError(f"only a drawing waiting for review can be moved this way (this one is {job['status']})")
                if not self.can_review(job, by):
                    raise Forbidden("The studio's review policy reserves this decision for the person. Leave a note with your assessment instead.")
                old = self.job_placement(job)
                self._check_scale(old, rect)
                job["result"]["placement"] = rect
                job.setdefault("events", []).append({"ts": now(), "status": "review", "by": by, "message": "Moved or resized in the shot"})
                self.store.put("jobs", job)
            self.bus.publish("job.placement", f"Moved: {job['title']}", by, job_id=job_id, shot_id=job.get("shot_id"))
            return job
        with self.lock:
            d = self._get("drawings", drawing_id or "")
            if not d.get("blob"):
                raise StudioError("that drawing has no approved picture to move")
            if by != "user" and policy.get(d.get("origin") or "key", "human") not in ("agent", "auto"):
                raise Forbidden("The studio's review policy reserves changes to an approved drawing for the person. Leave a note instead.")
            old = d.get("placement")
            if old:
                self._check_scale(old, rect)
            d["history"].append({"blob": d["blob"], "job": d.get("approved_job"), "placement": old})
            d["placement"] = rect
            self.store.put("drawings", d)
        shot = self.shot(d["shot_id"])
        member = next((c for c in shot["cast"] if c["layer_id"] == d["layer_id"]), None)
        name = member["name"] if member else "a drawing"
        self.bus.publish("drawings.placed", f"Moved the drawing of {name} at frame {d['frame']}", by, shot_id=d["shot_id"],
                         layer_id=d["layer_id"], drawing_id=d["id"], frame=d["frame"], **self._why_data(by))
        self._act(by, f"Moved or resized the drawing of {name} at frame {d['frame']}", shot_id=d["shot_id"], layer_id=d["layer_id"],
                  project_id=shot.get("project_id"), f=d["frame"])
        return d

    @staticmethod
    def _check_scale(old, new):
        if old and old[2] > 0 and old[3] > 0 and not (0.05 <= new[2] / old[2] <= 20 and 0.05 <= new[3] / old[3] <= 20):
            raise StudioError("that would make the drawing more than twenty times larger or smaller")

    # ---- Approving an edit --------------------------------------------------------------------------------------------------------------------
    def _approve_edit(self, job: dict, blob: str, by: str):
        """The edited picture becomes the drawing's (a new version: the old one stays in its history). Refused if the drawing has
        changed since the edit was asked for, unless the edit was made from a candidate that is still waiting, which it replaces."""
        d = self._get("drawings", job["drawing_id"])
        base = (job.get("request") or {}).get("base") or {}
        src = self.store.get("jobs", base["job_id"]) if base.get("job_id") else None
        replaces = bool(src and src["status"] == "review" and (src.get("result") or {}).get("blob") == base.get("blob"))
        if d.get("blob") and d["blob"] != base.get("blob") and not replaces:
            raise StudioError("The drawing changed after this edit was asked for, so approving it would undo that change. Reject it "
                              "and mark the part again on the drawing as it is now.")
        if d.get("blob"):
            d["history"].append({"blob": d["blob"], "job": d.get("approved_job"), "placement": d.get("placement")})
        placement = (job.get("result") or {}).get("placement") or base.get("placement") or d.get("placement")
        d.update({"blob": blob, "approved_job": job["id"], "status": "approved", "job_id": job["id"], "placement": placement})
        if replaces:   # made from what the candidate was made from (an edit of an approved drawing keeps the drawing's own record)
            d["made_from"] = (src.get("frozen") or {}).get("made_from")
        self.store.put("drawings", d)
        if d.get("face"):   # a mouth or eyes drawing: the frames that show its picture again follow it
            self._sync_reuse(d)
        if replaces:   # the candidate this edit was made from is replaced by it
            src["review"] = {"by": by, "verdict": "rejected", "note": "Replaced by its edited version", "ts": now()}
            self.set_job(src, "rejected", by, f"Replaced by its edited version: {job['title']}")
