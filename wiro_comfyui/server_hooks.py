"""Hooks into the ComfyUI server: the prompt scrubber and the route the
browser extension uses to hand over a key. See keystore.py."""

from __future__ import annotations

import logging
import re

from . import keystore

log = logging.getLogger("comfyui-wiro")
_registered = False


def register() -> None:
    global _registered
    if _registered:
        return
    try:
        from aiohttp import web
        from server import PromptServer
    except ImportError:
        return  # not running inside ComfyUI (tests, scripts)
    instance = getattr(PromptServer, "instance", None)
    if instance is None:
        return

    instance.add_on_prompt_handler(keystore.scrub_prompt)

    @instance.routes.post("/wiro/secret")
    async def register_secret(request):
        try:
            body = await request.json()
        except Exception:
            body = None
        value = body.get("value") if isinstance(body, dict) else None
        if not isinstance(value, str) or not value.strip():
            return web.json_response({"error": "value is required"}, status=400)
        try:
            ref = keystore.put(value)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        return web.json_response({"ref": ref})

    @instance.routes.get("/wiro/prices")
    async def prices(request):
        """Price tables for the browser extension's price display (public catalog data)."""
        from . import catalog
        from .nodes import FIXED_NODE_MODELS

        current = catalog.is_current()
        tables = price_tables(catalog.models(), catalog.llm_models(), FIXED_NODE_MODELS, current)
        catalog.refresh_old()  # for the next time the browser asks
        return web.json_response({**tables, "current": current})

    _registered = True


def _files_asked(option: dict) -> int:
    """How many files a price option asks for: the numbers of its QUANTITY inputs together."""
    counts = (re.fullmatch(r"QUANTITY:(\d+)", str(want)) for want in option["inputs"].values())
    return sum(int(count.group(1)) for count in counts if count)


def _file_inputs(model: dict) -> dict:
    """{node: its file inputs, see category_nodes.file_inputs} for the nodes that run a model."""
    from . import roles
    from .category_nodes import file_inputs
    from .nodes import FIXED_NODE_FILES, FIXED_NODE_MODELS, run_model_file_inputs

    planned = {spec["node"]: file_inputs(spec, plan)
               for spec in roles.CATEGORY_SPECS for _, plan in roles.models_for(spec, [model])}
    fixed = {node: FIXED_NODE_FILES[node] for node, slug in FIXED_NODE_MODELS.items() if slug == model["slug"]}
    return {**planned, **fixed, "WiroRunModel": run_model_file_inputs(model.get("params") or [])}


def _model_prices(model: dict, discounts: bool = True) -> dict:
    """What the browser needs to show a model's price. The amounts are after the model's discount."""
    discount = (model.get("discount") or 0) if discounts else 0

    def off(amount):
        return round(amount * (1 - discount / 100), 12) if discount and amount else amount

    # Wiro AI bills the option that fits a run and asks for the most files, the first in the
    # list on a tie. In this order that is the first one that fits.
    options = [{**option, **{key: off(option[key]) for key in ("price", "extra", "input") if key in option}}
               for option in sorted(model.get("price") or [], key=_files_asked, reverse=True)]
    prices = {"price": options, "cps": off(model.get("cps")), "approx": off(model.get("approx"))}
    if discount:
        prices["discount"] = discount
    # The settings the options name, and the one that limits how many images Wan 2.7 Image makes.
    named = {key for option in options for key in option["inputs"]} | {"enableSequential"}
    defaults = {p["id"]: p["default"] for p in model.get("params") or [] if p["id"] in named and p.get("default")}
    if defaults:
        prices["defaults"] = defaults  # what Wiro AI fills in for a setting the run leaves out
    # An option asks for files, or each input image adds to its price.
    if any(option.get("input") or any(str(want).startswith("QUANTITY:") for want in option["inputs"].values())
           for option in options):
        prices["files"] = _file_inputs(model)
    return prices


def price_tables(models: list, llm_models: list, fixed: dict, discounts: bool = True) -> dict:
    return {
        "models": {m["slug"]: _model_prices(m, discounts) for m in models},
        "llm": {m["id"]: {"prompt": m.get("prompt"), "completion": m.get("completion")} for m in llm_models},
        "fixed": dict(fixed),
    }
