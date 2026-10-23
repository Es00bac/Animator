"""Context strategies: what the image model is given with each drawing of a character (docs/design.md "Quality reel").

A key drawing, an in-between or a face drawing is made from a pose guide and a number of other pictures that are there to help
it: the model sheet, the neighbouring drawings, a strip of the motion around the frame, the same pose from other angles, the
background, and so on (`Studio.freeze`, "What a drawing job is given"). Which of them help, and which only crowd the model, has
to be measured on real drawings, so a *strategy* names a set of them and the same hard cases can be drawn under each one and
compared (`animator/reel.py`).

The project setting `context` names a strategy. `Studio.freeze` asks `strategy.uses(input)` at each optional input and
`strategy.views(...)` for how many model-sheet views, and records the name in the job it freezes (`frozen["context"]`). `full`
is today's behaviour and the default: a project that names nothing gets every input, so nothing changes unless somebody asks.

What is never optional: the pose guide, the drawings an in-between is drawn between (and a key's nearest drawings), the hero
view of the model sheet, and the drawing a split cel joins or is laid on. They are the endpoints of the motion and the source of
the design; a strategy that took them away would not be drawing the same thing.
"""

from dataclasses import dataclass

from .errors import StudioError

# The optional inputs of a drawing job, each with what it is (the pictures are named and explained in animator/sees.py).
INPUTS = {
    "detail_sheets": "the character's expressions, mouth shapes and hands sheets, when the frame needs one",
    "anchors": "the run's original approved keys, given to a deep in-between as the source of the design",
    "held_design": "the library design of what the character holds, so it is drawn in the hand exactly like that",
    "motion_strip": "the mannequin at the frames around this one, one panel each: where every limb comes from and goes",
    "overlays": "each neighbouring drawing with its own mannequin drawn over it",
    "labeled": "the labeled copy of the pose guide: which hand and foot is which, with arrows from the neighbours",
    "light_study": "the same mannequin lit by the shot's lights",
    "turnaround": "the same pose from three more angles in one image",
    "backdrop": "the background behind the character, for scale, perspective and light",
    "style": "the project's art style sample",
}
VIEWS_ALL = None   # every view of the model sheet, the one nearest the camera's angle first (the hero view always leads)


@dataclass(frozen=True)
class Strategy:
    name: str
    summary: str
    off: frozenset = frozenset()    # the optional inputs this strategy leaves out
    view_limit: int | None = VIEWS_ALL   # how many model-sheet views it gives (the hero view always counts)

    def uses(self, what: str) -> bool:
        """Whether the optional input `what` (a key of INPUTS) is given."""
        return what not in self.off

    def views(self, ranked: list) -> list:
        """The model-sheet views to give, from `ranked` (the hero view first, then by angle): all of them, or the first few."""
        return list(ranked) if self.view_limit is None else list(ranked)[:max(1, self.view_limit)]

    def describe(self) -> dict:
        """What the strategy gives and leaves out, for a report."""
        return {"name": self.name, "summary": self.summary, "off": sorted(self.off), "views": self.view_limit or "all",
                "gives": [k for k in INPUTS if self.uses(k)]}


DEFAULT = "full"
STRATEGIES = {s.name: s for s in (
    Strategy("full", "Everything the studio can give a drawing: today's behaviour."),
    Strategy("lean", "Only the hero view, the pose guide and the endpoints: no strip, turnaround, anchors, detail sheets, overlays, "
                     "labeled copy, light study, backdrop, held design or style.", frozenset(INPUTS), 1),
    Strategy("no_motion_strip", "Everything except the strip of the motion around the frame.", frozenset({"motion_strip"})),
    Strategy("no_turnaround", "Everything except the same pose from three more angles.", frozenset({"turnaround"})),
    Strategy("no_anchors", "Everything except the run's original keys given to a deep in-between.", frozenset({"anchors"})),
    Strategy("one_view", "Everything except the extra model-sheet views: the hero view only.", frozenset(), 1),
    Strategy("no_detail_sheets", "Everything except the expressions, mouth shapes and hands sheets.", frozenset({"detail_sheets"})),
)}


def names() -> list:
    return list(STRATEGIES)


def get(name) -> Strategy:
    """The strategy called `name`; a StudioError that lists the names when there is none."""
    try:
        return STRATEGIES[str(name)]
    except KeyError:
        raise StudioError(f"context is one of {', '.join(STRATEGIES)} (not {name!r}): it says what the image model is given with "
                          "each drawing") from None


def check(name) -> str:
    """`name` as a project setting: a known strategy, or an error in words."""
    return get(name).name


def of(project: dict | None) -> Strategy:
    """The strategy a project names; `full` for one that names none (or a name this studio no longer has: a drawing must never fail
    over a setting)."""
    return STRATEGIES.get(str((project or {}).get("context") or DEFAULT)) or STRATEGIES[DEFAULT]
