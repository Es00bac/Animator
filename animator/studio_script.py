"""Studio operations for the script: keep and edit it, link things to its lines, and read it back with what each line made and
what has gone stale (the parser is animator/script.py, the design is in docs/design.md "Script"). `Studio` inherits these.

Storage: collection `scripts`, one document per project (id = the project's id): {text, version, by, summary}; every saved
version is also kept (collection `script_versions`, the last HISTORY of them) so nothing the person wrote is ever lost.
Links: an item made from a line carries `source = {project_id, element_id, text}` itself (assets, scenes, shots, cast
members, sound cues; a cast member's `motions` list holds sourced frame ranges), so deleting the item deletes its link.
"""

import re

from . import audio, model, scenes, script
from .errors import Conflict, NeedsReason, NotFound, StudioError
from .store import new_id, now

HISTORY = 40      # earlier versions of a script kept
LINK_KEYS = ("asset_id", "scene_id", "shot_id", "cast_id", "cue_id")
QUIET = "quiet"   # events that only say the person's draft was saved: the Activity feed does not show them


def _words(name) -> list:
    return re.sub(r"[^a-z0-9]+", " ", str(name).lower()).split()


def _match_asset(name: str, assets: list):
    """The library item a name in the script stands for: the same words, else the shortest name that contains them
    (MARA -> Mara Voss)."""
    want = _words(name)
    if not want:
        return None
    exact = [a for a in assets if _words(a["name"]) == want]
    if exact:
        return exact[0]
    inside = [a for a in assets if set(want) <= set(_words(a["name"]))]
    return min(inside, key=lambda a: len(a["name"])) if inside else None


def _shot_at(shots: list, frame: int) -> tuple:
    """(the shot of a scene that shows scene frame `frame`, the frame in it); the first shot when none does."""
    best = None
    for s in sorted(shots, key=lambda x: int((scenes.link(x) or {}).get("start") or 0)):
        a = int(scenes.link(s).get("start") or 0)
        best = best or s
        if a <= frame < a + int(s["duration"]):
            return s, frame - a
    if best:
        return best, max(0, frame - int(scenes.link(best).get("start") or 0))
    return None, frame


class ScriptMixin:
    # Which project, which document -------------------------------------------------------------------------------------
    def script_project(self, project_id: str | None = None, by: str = "user") -> str:
        """The project a script call is about: the one named, else the one the calling director's conversation is in, else the
        only project (or the only one with a script)."""
        if project_id:
            return self.project(project_id)["id"]
        pid = self.directors.project_of(by) if self.directors and by != "user" else None
        if pid and self.store.get("projects", pid):
            return pid
        projects = self.list_projects()
        if len(projects) == 1:
            return projects[0]["id"]
        with_script = [p for p in projects if self.store.get("scripts", p["id"])]
        if len(with_script) == 1:
            return with_script[0]["id"]
        raise StudioError("which project? give project_id (project_list shows them)")

    def _parsed(self, pid: str, doc: dict | None) -> dict:
        """The parsed script, kept until the text changes."""
        if not doc:
            return script.parse("")
        cache = self.__dict__.setdefault("_script_cache", {})
        hit = cache.get(pid)
        if hit and hit[0] == doc["version"] and hit[1] == len(doc["text"]):
            return hit[2]
        parsed = script.parse(doc["text"])
        cache[pid] = (doc["version"], len(doc["text"]), parsed)
        return parsed

    def script_digest(self, project_id: str) -> dict:
        """What the overview says of a project's script ({} when it has none)."""
        row = self.store.peek("scripts", project_id, "version", "summary")   # not the whole text: the overview is asked for often
        return {"script": {"version": row[0], **(row[1] or {})}} if row else {}

    # Links: what was made from which line -------------------------------------------------------------------------------
    def _take_state(self, cue: dict) -> str:
        """none | making | review | approved | stale | failed: where a sound cue's recording stands."""
        if audio.is_stale(cue):
            return "stale"
        if cue.get("take"):
            return "approved"
        states = [(self.store.get("jobs", j) or {}).get("status") for j in cue.get("takes") or []]
        if "review" in states:
            return "review"
        if any(s in ("waiting", "queued", "running") for s in states):
            return "making"
        return "failed" if "failed" in states else "none"

    def _script_links(self, pid: str) -> list:
        """[{source, item}] for everything of the project that carries a source: assets, scenes, shots, cast members, their
        motions and sound cues. `item` is a digest the interface and the director can act on."""
        needle = script.source_needle(pid)

        def mine(src):
            return isinstance(src, dict) and src.get("project_id") == pid and bool(src.get("element_id"))

        out = []
        for a in self.store.containing("assets", needle):
            if mine(a.get("source")):
                person = a["kind"] in ("character", "composite")
                out.append({"source": a["source"], "item": {
                    "type": "asset", "id": a["id"], "asset_id": a["id"], "kind": a["kind"], "name": a["name"],
                    "workspace": a.get("workspace"), "ready": model.asset_ready(a),
                    **({"voice": bool(self.voice_of(a["id"])[0])} if person else {})}})
        scene_docs, shot_docs = self.store.containing("scenes", needle), self.store.containing("shots", needle)
        if not (scene_docs or shot_docs):
            return out
        by_scene = {}
        for sh in self.store.list("shots", project_id=pid):
            if scenes.link(sh):
                by_scene.setdefault(scenes.link(sh)["id"], []).append(sh)

        def inner(doc, scene_id, shot_id, pick):
            """Cast members, their motions and the sound cues kept in a scene or a shot that stands alone."""
            members = {m["id"]: m for m in doc.get("cast") or []}
            where = {"scene_id": scene_id, "shot_id": shot_id}
            for m in members.values():
                if mine(m.get("source")):
                    sid, f = pick(0)
                    out.append({"source": m["source"], "item": {"type": "cast", "id": m["id"], "cast_id": m["id"], "name": m["name"],
                                                                "asset_id": m["asset_id"], **where, "shot_id": sid, "frame": f}})
                for mo in m.get("motions") or []:
                    if mine(mo.get("source")):
                        sid, f = pick(mo["start"])
                        out.append({"source": mo["source"], "item": {
                            "type": "motion", "id": mo["id"], "cast_id": m["id"], "cast": m["name"], "name": mo.get("what") or "movement",
                            "start": mo["start"], "end": mo["end"], **where, "shot_id": sid, "frame": f}})
            for c in doc.get("audio") or []:
                if mine(c.get("source")):
                    sid, f = pick(c["start"])
                    speaker = (members.get(c.get("cast_id")) or {}).get("name")
                    out.append({"source": c["source"], "item": {
                        "type": "cue", "id": c["id"], "cue_id": c["id"], "kind": c["kind"], "name": audio.label(c, speaker),
                        "start": c["start"], **where, "shot_id": sid, "frame": f, "take": self._take_state(c)}})

        for sc in scene_docs:
            shots = by_scene.get(sc["id"], [])

            def pick(frame, shots=shots):
                shot, f = _shot_at(shots, int(frame))
                return (shot["id"] if shot else None), f

            if mine(sc.get("source")):
                sid, _ = pick(0)
                out.append({"source": sc["source"], "item": {"type": "scene", "id": sc["id"], "scene_id": sc["id"], "name": sc["name"],
                                                             "shot_id": sid, "frame": 0, "shots": len(shots)}})
            inner(sc, sc["id"], None, pick)
        for sh in shot_docs:
            ln = scenes.link(sh)
            if mine(sh.get("source")):
                out.append({"source": sh["source"], "item": {"type": "shot", "id": sh["id"], "shot_id": sh["id"], "name": sh["name"],
                                                             "scene_id": ln["id"] if ln else None, "frame": 0}})
            if not ln:
                inner(sh, None, sh["id"], lambda frame, sid=sh["id"]: (sid, int(frame)))
        return out

    def script_source(self, source, project_id: str | None = None, by: str = "user") -> dict | None:
        """The `source` record for the `source` argument of a creation call: a line id from script_get ("s2.d.1a2b3c4d"),
        or "project_id/line id". None when no source was given. Refused when the script has no such line."""
        if not source:
            return None
        if isinstance(source, dict):
            hint, eid = source.get("project_id") or project_id, source.get("element_id")
        elif "/" in str(source):
            hint, _, eid = str(source).strip().rpartition("/")
        else:
            hint, eid = project_id, str(source).strip()
        try:
            pid = self.script_project(hint or None, by)
        except StudioError:
            raise StudioError("say which project the script line is from: source is \"project_id/line id\"") from None
        parsed = self._parsed(pid, self.store.get("scripts", pid))
        element = script.Index(parsed["elements"]).by_id.get(eid)
        if not element:
            raise StudioError(f"there is no line {eid} in the script (script_get with a scene lists its lines with their ids)")
        return script.make_source(pid, element)

    # Reading ---------------------------------------------------------------------------------------------------------------
    def script_view(self, project_id: str | None = None, version: int | None = None, by: str = "user") -> dict:
        """The script as the interface and the director read it: text, elements (each with the things made from it and the
        stale ones), scenes with a breakdown status, a summary and the stale lines. `version` reads an earlier text."""
        pid = self.script_project(project_id, by)
        doc = self.store.get("scripts", pid)
        if version is not None:
            old = self.store.get("script_versions", f"{pid}.{int(version)}")
            if not old:
                raise NotFound(f"no version {version} of this script (the last {HISTORY} are kept; the current one is "
                               f"{doc['version'] if doc else 0})")
            return {"project_id": pid, "version": old["version"], "current_version": doc["version"] if doc else 0,
                    "text": old["text"], "by": old.get("by"), "why": old.get("why"), "ts": old.get("ts")}
        return self._script_state(pid, doc)

    def _script_state(self, pid: str, doc: dict | None, parsed: dict | None = None, links: list | None = None) -> dict:
        parsed = parsed or self._parsed(pid, doc)
        links = self._script_links(pid) if links is None else links
        index = script.Index(parsed["elements"])
        made, stale, stale_at, budget = {}, {}, {}, [25]
        for link in links:
            state, el, now_el = script.resolve(index, link["source"], budget)
            if el is not None:
                made.setdefault(el["id"], []).append({**link["item"], "state": "ok", **({"moved": True} if state == "moved" else {})})
                continue
            old = link["source"]["element_id"]
            entry = stale.get(old)
            if entry is None:
                entry = stale[old] = {"element_id": old, "was": link["source"]["text"], "items": [],
                                      "now": {"element_id": now_el["id"], "text": now_el["text"], "scene": now_el["scene"],
                                              "line": now_el["line"]} if now_el else None}
                if now_el:
                    stale_at.setdefault(now_el["id"], []).append(entry)
            entry["items"].append({**link["item"], "state": "stale"})
        elements = []
        for e in parsed["elements"]:
            out = dict(e)
            if e["id"] in made:
                out["links"] = made[e["id"]]
            if e["id"] in stale_at:
                out["stale"] = [{"was": en["was"], "items": en["items"]} for en in stale_at[e["id"]]]
            elements.append(out)
        scene_list = self._scene_status(parsed, made, list(stale.values()))
        summary = self._script_summary(parsed["summary"])
        project = self.project(pid)
        return {"project_id": pid, "project": project["name"], "version": doc["version"] if doc else 0,
                "by": doc.get("by") if doc else None, "updated": doc.get("updated") if doc else None,
                "text": doc["text"] if doc else "", "meta": parsed["meta"], "elements": elements, "scenes": scene_list,
                "summary": summary, "stale": sorted(stale.values(), key=lambda s: s["element_id"]), "linked": len(links)}

    @staticmethod
    def _scene_status(parsed: dict, made: dict, stale: list) -> list:
        """The scenes with `status` (none | partly | done | stale) and `counts`. A scene is done when its heading made a scene
        or a shot and every spoken line has a sound cue."""
        by_id = {e["id"]: e for e in parsed["elements"]}
        out = []
        for sc in parsed["scenes"]:
            ids = set(sc["elements"])
            late = [it for en in stale for it in en["items"]
                    if (en["now"] and en["now"]["element_id"] in ids)
                    or (not en["now"] and en["element_id"].split(".")[0] == f"s{script.token(sc['number'])}")]
            fresh = [li for i in sc["elements"] for li in made.get(i, [])]
            spoken = [i for i in sc["elements"] if by_id[i]["kind"] == "dialogue"]
            voiced = sum(1 for i in spoken if any(li["type"] == "cue" for li in made.get(i, [])))
            set_up = bool(sc["id"]) and any(li["type"] in ("scene", "shot") for li in made.get(sc["id"], []))
            status = "stale" if late else "none" if not fresh else "done" if set_up and voiced == len(spoken) else "partly"
            out.append({**sc, "status": status, "counts": {"made": len(fresh), "stale": len(late), "dialogue": len(spoken), "cues": voiced}})
        return out

    def _script_summary(self, summary: dict) -> dict:
        """The parser's summary with the library item each speaking role and each place already has (matched by name)."""
        assets = self.store.list("assets")
        people = [a for a in assets if a["kind"] in ("character", "composite")]
        places = [a for a in assets if a["kind"] in ("environment", "architecture")]
        roles = []
        for r in summary["characters"]:
            a = _match_asset(r["name"], people)
            roles.append({**r, "asset_id": a["id"] if a else None, "voice": bool(a and self.voice_of(a["id"])[0])})
        spots = []
        for p in summary["locations"]:
            a = _match_asset(p["name"], places)
            spots.append({**p, "asset_id": a["id"] if a else None})
        return {**summary, "characters": roles, "locations": spots}

    # Writing ---------------------------------------------------------------------------------------------------------------
    def update_script(self, project_id: str | None = None, text: str | None = None, append: str | None = None,
                      find: str | None = None, replace: str | None = None, base_version: int | None = None,
                      by: str = "user") -> dict:
        """Change the script: `text` replaces it all, `append` adds scenes at the end, `find` + `replace` change one exact
        passage (it must stand once). `base_version`: refused (409) when the script has been saved since that version.
        The person's edit of lines that things were made from needs a reason (X-Animator-Why); other saves, and the
        director's, do not. Returns the script as script_view does."""
        pid = self.script_project(project_id, by)
        if sum(x is not None for x in (text, append, find)) != 1:
            raise StudioError("give exactly one of: text (replaces the whole script), append (adds at the end), find with replace")
        why = getattr(self._why, "value", "") if by == "user" else ""
        with self.lock:
            project = self.project(pid)
            doc = self.store.get("scripts", pid) or {"id": pid, "project_id": pid, "text": "", "version": 0}
            if base_version is not None and int(base_version) != doc["version"]:
                raise Conflict(f"The script was changed by someone else (version {doc['version']}, yours is {base_version}). "
                               "Load the newer one first.")
            old = doc["text"]
            if text is not None:
                new = script.clean(text)
            elif append is not None:
                add = script.clean(append).strip("\n")
                if not add.strip():
                    raise StudioError("there is nothing to append")
                new = (old.rstrip("\n") + "\n\n" if old.strip() else "") + add + "\n"
            else:
                find = script.clean(find)
                if not find:
                    raise StudioError("find is the passage to change")
                count = old.count(find)
                if count != 1:
                    raise StudioError("that passage is not in the script (script_get with text shows it exactly)" if not count else
                                      f"that passage stands {count} times in the script: include more of the words around it")
                new = old.replace(find, script.clean(replace or ""), 1)
            if len(new) > script.MAX_CHARS:
                raise StudioError(f"a script is at most {script.MAX_CHARS:,} characters")
            if new == old:
                return self._script_state(pid, self.store.get("scripts", pid))
            before, after = self._parsed(pid, doc if old else None), script.parse(new)
            links = self._script_links(pid)
            ib, ia = script.Index(before["elements"]), script.Index(after["elements"])
            touched = [li for li in links if script.locate(ib, li["source"]) and not script.locate(ia, li["source"])]
            lines = sorted({li["source"]["element_id"] for li in touched})
            if by == "user" and touched and not why:
                shown = " and ".join(f"“{next(li['source']['text'] for li in touched if li['source']['element_id'] == i)[:50]}”" for i in lines[:2])
                raise NeedsReason(f"The director already made things from {shown}{f' and {len(lines) - 2} more lines' if len(lines) > 2 else ''}"
                                  " — say why you are changing " + ("them" if len(lines) > 1 else "it") +
                                  ": it reads your reason when it brings those things up to date.")
            doc.update({"text": new, "version": doc["version"] + 1, "by": by, "chars": len(new),
                        "summary": {"scenes": after["summary"]["scenes"], "lines": after["summary"]["dialogue_lines"],
                                    "characters": len(after["summary"]["characters"])}})
            self.store.put("scripts", doc)
            self.store.put("script_versions", {"id": f"{pid}.{doc['version']}", "project_id": pid, "version": doc["version"],
                                               "text": new, "by": by, "why": why, "ts": now()})
            if doc["version"] > HISTORY:
                self.store.delete("script_versions", f"{pid}.{doc['version'] - HISTORY}")
            change = script.changes(before["elements"], after["elements"])
            if by == "user" and touched:   # the director reads the person's changes, with their reasons, at its next turn
                self.store.put("actions", {"id": new_id("act"), "ts": now(), "by": by, "shot_id": None, "project_id": pid,
                                           "where": "the script", "why": why,
                                           "message": f"Changed the script: {change['changed']} line(s) edited, {change['added']} added, "
                                                      f"{change['removed']} removed; things made from the old lines are out of date"})
            self.__dict__.setdefault("_script_cache", {})[pid] = (doc["version"], len(new), after)
            state = {**self._script_state(pid, doc, after, links), "changes": change}
        self.bus.publish("script.updated", f"{'Edited' if by == 'user' else 'Wrote'} the script of “{project['name']}” "
                         f"(version {doc['version']})", by, project_id=pid, version=doc["version"], changes=change,
                         **({QUIET: True} if by == "user" and not touched else {}), **({"why": why} if why else {}))
        return state

    def link_script(self, project_id: str | None, element_id: str, items: list, remove: bool = False, by: str = "user") -> dict:
        """Record that `items` were made from a line of the script (or, with remove, that they were not). An item is
        {asset_id} | {scene_id} | {shot_id} | {cast_id, shot_id | scene_id} | {cue_id, shot_id | scene_id} | a motion:
        {cast_id, shot_id | scene_id, start, end, what}. An item linked again moves to the new line."""
        pid = self.script_project(project_id, by)
        doc = self.store.get("scripts", pid)
        element = script.Index(self._parsed(pid, doc)["elements"]).by_id.get(element_id)
        if not element:
            raise StudioError(f"there is no line {element_id} in the script (script_get with a scene lists its lines with their ids)")
        if not isinstance(items, list) or not items:
            raise StudioError("items is a list of the things made from the line: {asset_id}, {scene_id}, {shot_id}, "
                              "{cast_id, shot_id}, {cue_id, shot_id}, or a motion {cast_id, shot_id, start, end, what}")
        src = None if remove else script.make_source(pid, element)
        with self.lock:
            done = [self._link_item(it, src) for it in items]
        self.bus.publish("script.linked", f"{'Unlinked' if remove else 'Linked'} {len(done)} item(s) {'from' if remove else 'to'} the "
                         f"script line “{script.norm(element['text'])[:60]}”", by, project_id=pid, element_id=element_id)
        return {"element_id": element_id, "items": done}

    # one item: write (or take away) its source -----------------------------------------------------------------------------
    @staticmethod
    def _put_source(doc: dict, src: dict | None):
        if src is None:
            doc.pop("source", None)
        else:
            doc["source"] = src

    def _container(self, it: dict) -> tuple:
        """(document, collection, frame offset) that holds the cast and the sound of the shot or scene an item names. A
        shot cut from a scene keeps them in the scene, whose frames start `offset` frames before the shot's."""
        if it.get("scene_id") and it.get("shot_id"):
            raise StudioError("name the shot (shot_id) or its scene (scene_id) a cast member or cue is in, not both")
        if it.get("scene_id"):
            return self._get("scenes", it["scene_id"]), "scenes", 0
        if not it.get("shot_id"):
            raise StudioError("say which shot (shot_id) or scene (scene_id) the cast member or cue is in")
        shot = self._get("shots", it["shot_id"])
        ln = scenes.link(shot)
        sc = self.store.get("scenes", ln["id"]) if ln else None
        return (sc, "scenes", int(ln.get("start") or 0)) if sc else (shot, "shots", 0)

    def _link_item(self, it: dict, src: dict | None) -> dict:
        if not isinstance(it, dict):
            raise StudioError("each item is an object such as {asset_id: ...}")
        bad = [k for k in it if k not in (*LINK_KEYS, "start", "end", "what")]
        if bad:
            raise StudioError(f"unknown item field(s) {', '.join(bad)}; use {', '.join(LINK_KEYS)}, start, end, what")
        if it.get("cue_id"):
            doc, coll, _off = self._container(it)
            cue = self._find(doc.get("audio") or [], it["cue_id"], "audio cue")
            self._put_source(cue, src)
            self.store.put(coll, doc)
            return {"type": "cue", "id": cue["id"]}
        if it.get("cast_id"):
            doc, coll, off = self._container(it)
            member = self._find(doc.get("cast") or [], it["cast_id"], "cast member")
            if it.get("start") is None and it.get("end") is None:
                self._put_source(member, src)
                result = {"type": "cast", "id": member["id"]}
            else:
                try:
                    a, b = int(it["start"]) + off, int(it["end"]) + off
                except (KeyError, TypeError, ValueError):
                    raise StudioError("a motion needs start and end frames") from None
                if a > b:
                    raise StudioError("a motion starts before it ends")
                motions = member.setdefault("motions", [])
                same = next((m for m in motions if m["start"] == a and m["end"] == b), None)
                if src is None:
                    member["motions"] = [m for m in motions if m is not same]
                elif same:
                    same["source"] = src
                    same["what"] = script.norm(it.get("what") or same.get("what"))[:80]
                else:
                    same = {"id": new_id("mot"), "what": script.norm(it.get("what"))[:80], "start": a, "end": b, "source": src}
                    motions.append(same)
                result = {"type": "motion", "id": (same or {}).get("id"), "start": a - off, "end": b - off}
            self.store.put(coll, doc)
            return result
        if it.get("asset_id"):
            asset = self.asset(it["asset_id"])
            self._put_source(asset, src)
            self.store.put("assets", asset)
            return {"type": "asset", "id": asset["id"]}
        if it.get("scene_id") and not it.get("shot_id"):
            sc = self.scene(it["scene_id"])
            self._put_source(sc, src)
            self.store.put("scenes", sc)
            return {"type": "scene", "id": sc["id"]}
        if it.get("shot_id") and not it.get("scene_id"):
            shot = self._get("shots", it["shot_id"])
            self._put_source(shot, src)
            self.store.put("shots", shot)
            return {"type": "shot", "id": shot["id"]}
        raise StudioError("an item is one of: asset_id, scene_id, shot_id, cast_id (with shot_id or scene_id), cue_id (with "
                          "shot_id or scene_id), or a motion (cast_id, shot_id or scene_id, start, end)")
