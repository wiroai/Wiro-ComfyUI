"""The price badge names the price Wiro AI bills, on the live price lists that count files.

web/wiro_price.js runs in Node.js (price_badge.mjs). What a run sends comes from the nodes' own code, and the
option it is billed by from a rule written out here. Where the browser cannot know the option, such as with a
batch of images, the badge says "from" and the lowest price the run can come to.
"""

import itertools
import json
import os
import shutil
import subprocess
from collections import Counter
from functools import lru_cache

import pytest

from wiro_comfyui import catalog, category_nodes, media, nodes, roles, runner
from wiro_comfyui.client import WiroCredentials, WiroError
from wiro_comfyui.payload import file_params_from_tool, required_defaults_from_tool
from wiro_comfyui.server_hooks import price_tables
from wiro_comfyui.widgets import select_choices

HERE = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(HERE, "models_priced_by_files.json"), encoding="utf-8") as handle:
    MODELS = {model["slug"]: model for model in json.load(handle)["models"]}
QWEN = "qwen/qwen-image-2-1"
GPT = "openai/gpt-image-2-6-sunburst"

# What a connected input can come from.
LIVE = {"mode": 0}
UNSURE = [{"mode": 2}, {"mode": 4}, {"mode": 0, "isVirtualNode": True}, None]  # muted, bypassed, reroute, subgraph
OTHER_NODE = object()  # a setting that another node sets
LEFT_OUT = object()  # a setting that is not in Wiro Run Model's JSON


def gpt_image(price: float, image_price: float) -> dict:
    """GPT Image's file inputs and count, and a box for an image's URL as other models have. Each input image adds
    image_price to every output file."""
    options = [("low", price), ("high", price * 8)]
    return catalog.compact_model({
        "cleanslugowner": "openai", "cleanslugproject": "gpt-image-2-6-sunburst",
        "categories": ["text-to-image", "image-editing"],
        "dynamicprice": [{"inputs": {"quality": quality}, "price": cost, "priceInput": image_price,
                          "priceMethod": "per-output-file"} for quality, cost in options],
        "parameters": [{"items": [
            {"id": "inputImage", "type": "combinefileinput", "maxinputlength": 16},
            {"id": "inputImageUrl", "type": "text"},
            {"id": "inputImageMask", "type": "combinefileinput", "maxinputlength": 1},
            {"id": "inputImageMarkup", "type": "combinefileinput", "maxinputlength": 1},
            {"id": "prompt", "type": "textarea", "required": True},
            {"id": "quality", "type": "select", "defaultvalue": "low", "options": [{"value": q} for q, _ in options]},
            {"id": "samples", "type": "number", "defaultvalue": "1", "minvalue": "1", "maxvalue": "10"},
        ]}],
    })


def badges(models: list, specs: list, discounts: bool = True, **options) -> list:
    node = shutil.which("node")
    if node is None:
        if os.environ.get("CI"):
            pytest.fail("Node.js is needed to test the price badge")
        pytest.skip("Node.js is not installed")
    data = {"prices": price_tables(models, [], nodes.FIXED_NODE_MODELS, discounts), "nodes": specs, **options}
    done = subprocess.run([node, os.path.join(HERE, "price_badge.mjs")], input=json.dumps(data),
                          capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


# ------------------------------------------------- what a node sends, and what Wiro bills


class Sent(Exception):
    """Stops Wiro Run Model where it would send the run."""


@pytest.fixture(autouse=True)
def no_files_or_network(monkeypatch):
    """Files are left empty: an IMAGE is the size of its batch, AUDIO and VIDEO are one file."""
    def run_task(credentials, slug, params, uploads, **_kwargs):
        raise Sent(params, uploads)

    def model_info(_client, owner, project):
        params = catalog.model(f"{owner}/{project}")["params"]
        tool = {"parameters": [{"items": [{**p, "defaultvalue": p.get("default")} for p in params]}]}
        return runner.ModelInfo(file_params_from_tool(tool), required_defaults_from_tool(tool))

    monkeypatch.setattr(media, "image_batch_to_png", lambda size: [b""] * size)
    monkeypatch.setattr(media, "audio_to_wav", lambda _audio: b"")
    monkeypatch.setattr(media, "video_to_mp4", lambda _video: b"")
    monkeypatch.setattr(runner, "run_task", run_task)
    monkeypatch.setattr(runner, "model_info", model_info)
    yield
    catalog.set_for_tests([])


def sent_by(node: str, widgets: dict, files: dict) -> tuple:
    """(settings, uploads) of a run. files: the batch size at each connected input."""
    if node == "WiroRunModel":
        with pytest.raises(Sent) as sent:
            nodes.WiroRunModel().run(wiro_auth=WiroCredentials("key"), **widgets, **files)
        return sent.value.args
    if node in nodes.FIXED_NODE_MODELS:
        with pytest.raises(Sent) as sent:
            nodes.NODE_CLASS_MAPPINGS[node]().run(wiro_auth=WiroCredentials("key"), **widgets, **files)
        return sent.value.args
    spec = next(s for s in roles.CATEGORY_SPECS if s["node"] == node)
    held = {**widgets, **files}
    model_value = {"model": held["model"], **{k[len("model."):]: v for k, v in held.items() if k.startswith("model.")}}
    top = {role: held.get(category_nodes.ROLE_INPUTS[role][0]) for role in spec["roles"] if role != "text"}
    _, values, uploads, _, _ = category_nodes.build_request(spec, model_value, {"text": "a fox", **top})
    return values, uploads


def billed(model: dict, values: dict, uploads: list):
    """The option Wiro AI bills: of those that fit, the first that asks for the most files. None: by run time."""
    held = {p["id"]: p["default"] for p in model["params"] if p.get("default")} | values
    sent = Counter(upload.field for upload in uploads)

    def asked(want: str):
        return int(want[len("QUANTITY:"):]) if want.startswith("QUANTITY:") else None

    def fits(key: str, want: str) -> bool:
        if asked(want) is None:
            return str(held.get(key)) == want
        urls = held.get(key) or []
        return sent[key] + len(urls.split(",") if isinstance(urls, str) else urls) >= asked(want)

    fitting = [option for option in model["price"] if all(fits(*need) for need in option["inputs"].items())]
    return max(fitting, key=lambda option: sum(asked(w) or 0 for w in option["inputs"].values()), default=None)


# ------------------------------------------------- every state of a node


def named(model: dict) -> list:
    """The parameters the price options name."""
    keys = {key for option in model["price"] for key in option["inputs"]}
    return [p for p in model["params"] if p["id"] in keys]


def values_of(param: dict) -> list:
    if param["type"] == "select":
        return select_choices(param)[0]
    low, high = int(param["min"]), int(param["max"])
    return list(range(low, high + 1)) if high - low < 10 else [int(param["default"]), high]


def nodes_for(model: dict) -> dict:
    """{node: its file inputs that the price depends on}, for every node that runs the model."""
    fields = {p["id"] for p in named(model)}
    files = price_tables([model], [], {})["models"][model["slug"]]["files"]
    return {node: {name for name, (field, *_) in inputs.items() if field in fields} for node, inputs in files.items()}


def needs(model: dict, node: str, inputs: set, name: str) -> bool:
    """Whether a category node refuses to run without an input."""
    if node == "WiroRunModel":
        return False
    try:
        sent_by(node, {"model": model["slug"]}, {other: 1 for other in inputs - {name}})
    except WiroError:
        return True
    return False


def sizes(model: dict, name: str) -> range:
    """Batch sizes that reach every option of the model, and one more."""
    if "audio" in name or "video" in name:
        return range(1, 2)
    wants = (str(want) for option in model["price"] for want in option["inputs"].values())
    return range(1, max(int(want[len("QUANTITY:"):]) for want in wants if want.startswith("QUANTITY:")) + 2)


def states(model: dict, node: str, inputs: set, sources: list):
    """(widgets, connected inputs, every run they can be) for all settings of a node.

    A run is (widgets, files); a state with several runs is one the browser cannot tell apart."""
    settings = [p for p in named(model) if not p["type"].endswith("input")]
    names = sorted(inputs)
    connected = [combo for combo in itertools.product([LEFT_OUT, *sources], repeat=len(names))
                 if sum(source is not LEFT_OUT and source != LIVE for source in combo) < 2]
    for combo in connected:
        plugged = {name: source for name, source in zip(names, combo) if source is not LEFT_OUT}
        batches = [[(name, size) for size in ([] if plugged.get(name) == LIVE else [None])
                    + (list(sizes(model, name)) if name in plugged or needs(model, node, inputs, name) else [])]
                   for name in names]
        files = [{name: size for name, size in batch if size} for batch in itertools.product(*batches)]
        if node == "WiroRunModel":
            for picked in itertools.product(*([LEFT_OUT, *values_of(p)] for p in settings)):
                typed = {p["id"]: value for p, value in zip(settings, picked) if value is not LEFT_OUT}
                widgets = {"model": model["slug"], "prompt": "a fox", "parameters": json.dumps(typed)}
                yield widgets, plugged, [(widgets, batch) for batch in files]
            continue
        plan = roles.plan_model(next(s for s in roles.CATEGORY_SPECS if s["node"] == node), model)
        aliases = category_nodes.setting_aliases(plan["settings"] + plan["extra_files"])
        keys = [f"model.{aliases[p['id']]}" for p in settings]
        for picked in itertools.product(*([OTHER_NODE, *values_of(p)] for p in settings)):
            shown = {"model": model["slug"], **{key: values_of(p)[0] if value is OTHER_NODE else value
                                               for key, p, value in zip(keys, settings, picked)}}
            hidden = [[(key, v) for v in (values_of(p) if value is OTHER_NODE else [value])]
                      for key, p, value in zip(keys, settings, picked)]
            linked = {key: LIVE for key, value in zip(keys, picked) if value is OTHER_NODE}
            yield shown, {**plugged, **linked}, [({**shown, **dict(real)}, batch)
                                                 for real in itertools.product(*hidden) for batch in files]


@pytest.mark.parametrize("slug", MODELS)
def test_badge_names_the_billed_option_for_every_setting(slug):
    # Option n costs $n, so a price names its option, also where two options cost the same.
    model = {**MODELS[slug], "price": [{"inputs": option["inputs"], "price": number, "method": "per-run"}
                                       for number, option in enumerate(MODELS[slug]["price"], 1)]}
    catalog.set_for_tests([model])

    @lru_cache(maxsize=None)
    def price(node, widgets, files):
        try:
            option = billed(model, *sent_by(node, dict(widgets), dict(files)))
        except WiroError:
            return "refused"
        return option and option["price"]

    specs, expected = [], []
    for node, inputs in nodes_for(model).items():
        for widgets, connected, runs in states(model, node, inputs, [LIVE, *UNSURE]):
            prices = {price(node, tuple(w.items()), tuple(f.items())) for w, f in runs} - {"refused"}
            known = sorted(prices - {None})
            if not known:
                continue  # no price option fits: the run has no file to transcribe or restore
            specs.append({"type": node, "widgets": widgets, "inputs": connected})
            expected.append(f"${known[0]}.00 per run" if len(prices) == 1 else f"from ${known[0]}.00")
    wrong = [case for case in zip(specs, badges([model], specs), expected) if case[1] != case[2]]
    assert not wrong[:3], f"{len(wrong)} of {len(specs)} badges"


# ------------------------------------------------- in dollars


PRICED = {**MODELS, GPT: gpt_image(0.025, 0.01)}


def spec(node: str, slug: str, inputs=None, typed=None, **settings) -> dict:
    """A category node, a node made for one model, or Wiro Run Model with its JSON in typed, as the browser has it."""
    inputs = inputs or {}
    if node == "WiroRunModel":
        text = typed if isinstance(typed, str) else json.dumps(typed or {})
        return {"type": node, "widgets": {"model": slug, "prompt": "", "parameters": text, **settings}, "inputs": inputs}
    if node in nodes.FIXED_NODE_MODELS:
        return {"type": node, "widgets": settings, "inputs": inputs}
    model = PRICED[slug]
    plan = roles.plan_model(next(s for s in roles.CATEGORY_SPECS if s["node"] == node), model)
    aliases = category_nodes.setting_aliases(plan["settings"] + plan["extra_files"])
    widgets = {f"model.{aliases[p['id']]}": settings.get(p["id"], p["default"]) for p in plan["settings"]}
    return {"type": node, "widgets": {"prompt": "a fox", "model": slug, **widgets}, "inputs": inputs}


FLUX, IDEOGRAM, VQA = "black-forest-labs/flux-2-pro", "ideogram/v4-6", "sensenova/sensenova-u1-6-8b-vqa"
GPT_NODE = "WiroGPTImage26Sunburst"
REMIX = {"route": "remix", "quality": "medium", "size": "auto_4k"}


@pytest.mark.parametrize(("node", "expected"), [
    # Priced by whether there is an image.
    (spec("WiroTextToImage", QWEN), "$0.03 per run"),
    (spec("WiroTextToImage", QWEN, aspectRatio="16:9"), "$0.04 per run"),
    (spec("WiroTextToImage", QWEN, {"model.input_image": LIVE}), "$0.05 per run"),
    (spec("WiroImageEdit", QWEN, {"images": LIVE}), "$0.05 per run"),
    (spec("WiroImageEdit", QWEN, {"images": LIVE}, aspectRatio="16:9"), "$0.13 per run"),
    (spec("WiroImageEdit", QWEN, {"images": LIVE}, aspectRatio="16:9", samples=4), "$0.52 per run"),
    (spec("WiroImageEdit", QWEN), "$0.05 per run"),  # it does not run without an image
    (spec("WiroRunModel", QWEN), "$0.03 per run"),
    (spec("WiroRunModel", QWEN, {"image": LIVE}), "$0.05 per run"),
    (spec("WiroRunModel", QWEN, {"image": LIVE}, {"aspectRatio": "16:9", "samples": 4}), "$0.52 per run"),
    (spec("WiroRunModel", QWEN, typed={"inputImage": "https://example.com/a.png"}), "$0.05 per run"),
    # The image, or the number of samples, may not be what the node shows.
    (spec("WiroTextToImage", QWEN, {"model.input_image": {"mode": 2}}), "from $0.03"),
    (spec("WiroTextToImage", QWEN, {"model.input_image": LIVE, "model.samples": LIVE}), "from $0.05"),
    (spec("WiroRunModel", QWEN, {"image": LIVE, "parameters": LIVE}), "from $0.03"),
    (spec("WiroRunModel", QWEN, {"image": LIVE}, "{not JSON"), "from $0.05"),
    (spec("WiroRunModel", QWEN, {"model": LIVE}), ""),
    # Priced by the number of images: a connected one can be a batch, URLs can be counted.
    (spec("WiroRunModel", VQA, {"image": LIVE}), "from $0.03"),
    (spec("WiroRunModel", VQA, typed={"inputImage": ["https://example.com/a.png"] * 3}), "$0.09 per run"),
    (spec("WiroRunModel", VQA, typed={"inputImage": "https://example.com/a.png, https://example.com/b.png,"}),
     "$0.06 per run"),
    (spec("WiroRunModel", VQA, typed={"inputImage": "data:image/png;base64,AAAA"}), "$0.03 per run"),
    (spec("WiroRunModel", VQA, {"image": LIVE}, {"inputImage": ["https://example.com/a.png"] * 3}), "from $0.12"),
    # Priced per output megapixel, and with images for each of them too.
    (spec("WiroTextToImage", FLUX), "$0.03 per output megapixel"),
    (spec("WiroImageEdit", FLUX, {"images": LIVE}), "from $0.045"),
    # Priced per output file, by another field than the first image goes to.
    (spec("WiroTextToImage", IDEOGRAM), "$0.008 per output file"),
    (spec("WiroTextToImage", IDEOGRAM, samples=3), "$0.024 per run"),
    (spec("WiroTextToImage", IDEOGRAM, {"model.samples": LIVE}, samples=3), "$0.008 per output file"),
    (spec("WiroRunModel", IDEOGRAM, {"image": LIVE}, REMIX), "$0.12 per output file"),
    (spec("WiroRunModel", IDEOGRAM, {"image": LIVE}, REMIX, image_field="referenceImages"), "$0.20 per output file"),
    (spec("WiroRunModel", IDEOGRAM, {"image": LIVE, "image_field": LIVE}, REMIX), "from $0.12"),
    # Priced per output file, and each input image adds to every one of them. A connected image can be a batch.
    (spec("WiroTextToImage", GPT), "$0.025 per output file"),
    (spec("WiroTextToImage", GPT, samples=3), "$0.075 per run"),
    (spec("WiroTextToImage", GPT, {"model.input_image": LIVE}), "from $0.035"),
    (spec("WiroTextToImage", GPT, {"model.input_image": LIVE}, samples=3), "from $0.105"),
    (spec("WiroTextToImage", GPT, {"model.input_image_mask": LIVE, "model.input_image_markup": LIVE}),
     "$0.025 per output file"),  # a mask and a markup image are not input images
    (spec("WiroTextToImage", GPT, inputImageUrl="https://example.com/a.png", samples=2), "$0.07 per run"),
    (spec("WiroTextToImage", GPT, {"model.input_image_url": LIVE}), "from $0.025"),
    (spec("WiroImageEdit", GPT), "from $0.035"),
    (spec("WiroImageEdit", GPT, {"images": LIVE, "mask": LIVE}), "from $0.035"),
    (spec("WiroImageEdit", GPT, {"images": LIVE, "model.quality": LIVE}, samples=3), "from $0.105"),
    (spec(GPT_NODE, GPT, quality="low", samples=3), "$0.075 per run"),
    (spec(GPT_NODE, GPT, {"inputImage": LIVE}, quality="low", samples=3), "from $0.105"),
    (spec(GPT_NODE, GPT, {"inputImage": LIVE, "samples": LIVE}, quality="high", samples=3), "from $0.21"),
    (spec("WiroRunModel", GPT, {"image": LIVE}), "from $0.035"),
    (spec("WiroRunModel", GPT, {"image": LIVE}, {"inputImage": ["https://example.com/a.png"], "samples": 2}),
     "from $0.09"),
    (spec("WiroRunModel", GPT, {"parameters": LIVE}), "from $0.025"),
    # Priced per second of the audio or the video.
    (spec("WiroSpeechToText", "ai-sage/gigaam-v4"), "$0.00004 per second of input audio"),
    (spec("WiroRunModel", "wiro/speech-restoration", {"audio": LIVE}), "$0.0004 per second of input audio"),
    (spec("WiroRunModel", "wiro/speech-restoration", {"video": LIVE}), "$0.0004 per second of input video"),
])
def test_badge_in_dollars(node, expected):
    assert badges(list(PRICED.values()), [node]) == [expected]


@pytest.mark.parametrize(("price", "image_price", "typed", "expected"), [
    (0.006, 0.01, {"samples": "1"}, "$0.006 per output file"),
    (0.006, 0.01, {"inputImage": ["a.png"], "samples": "1"}, "$0.016 per output file"),
    (0.006, 0.01, {"inputImage": ["a.png", "b.png"], "samples": 3}, "$0.078 per run"),
    (0.025, 0.01, {"inputImage": ["a.png"], "inputImageMask": ["m.png"], "inputImageMarkup": ["k.png"],
                   "samples": "2"}, "$0.07 per run"),
    (0.025, 0.01, {"inputImage": ["a.png"], "inputImageUrl": "https://x.test/1.png,https://x.test/2.png",
                   "samples": "1"}, "$0.055 per output file"),
    (0.025, 0.01, {"inputImage": ["", " ", "a.png"], "samples": "1"}, "$0.035 per output file"),
    (0.025, 0.01, {"inputImage": "https://x.test/1.png", "samples": "2"}, "$0.07 per run"),
    (0.025, 0.01, {"inputImage": "https://x.test/w_400,h_300/1.png", "samples": "2"}, "$0.07 per run"),
    (0.025, 0.01, {"inputImage": ["a.png", "a.png"], "samples": "1"}, "$0.045 per output file"),
    (0.03, None, {"inputImage": ["a.png", "b.png"], "samples": "2"}, "$0.06 per run"),
    (0.05, 0.01, {"inputImage": ["a.png"], "n": "4"}, "$0.24 per run"),
    (0.211, 0.01, {"inputImageMultiple": ["a.png"] * 8, "inputImageUrlMultiple": ["b.png"] * 8, "samples": "10"},
     "$3.71 per run"),
])
def test_each_input_image_adds_to_every_output_file(price, image_price, typed, expected):
    assert badges([gpt_image(price, image_price)], [spec("WiroRunModel", GPT, typed=typed)]) == [expected]


def test_badge_takes_the_discount_off():
    offer = {**gpt_image(0.025, 0.01), "discount": 60}
    three = spec("WiroRunModel", GPT, typed={"inputImage": ["a.png", "b.png"], "samples": 3})
    unsure = spec("WiroRunModel", GPT, {"image": LIVE})
    assert badges([offer], [three, unsure]) == ["$0.054 per run (60% off)", "from $0.014 (60% off)"]
    # An old copy of the catalog: the discount may have ended, so the list price shows.
    assert badges([offer], [three, unsure], discounts=False) == ["$0.135 per run", "from $0.035"]


def test_an_open_page_asks_for_the_prices_again():
    model = gpt_image(0.025, 0.01)
    on, over = "$0.01 per output file (60% off)", "$0.025 per output file"

    def served(discount, current: bool = True) -> dict:
        return {**price_tables([{**model, "discount": discount}], [], {}, current), "current": current}

    later = [
        (59, served(None)),  # the discount has ended, and the page keeps its prices for an hour
        (2, served(None)),
        (61, served(60, current=False)),  # the server's copy is old: list prices, and it fetches a new one
        (0.4, served(60)),
        (0.2, served(60)),
    ]
    assert badges([{**model, "discount": 60}], [spec("WiroRunModel", GPT)], later=later) == [
        [on, on, 1], [on, over, 2], [over, over, 3], [over, over, 3], [over, on, 4],
    ]


@pytest.mark.parametrize(("priced", "discount", "expected"), [
    ({"dynamicprice": "", "approximatelycost": 0.0024}, 50, "~$0.0012 per run (50% off)"),
    ({"dynamicprice": "", "quegroupcps": "0.0006"}, "50", "$0.0003 per second of run time (50% off)"),
    ({"dynamicprice": [{"price": 0.0004, "priceMethod": "per-input-video-second"}]}, 50,
     "$0.0002 per second of input video (50% off)"),
    ({"dynamicprice": [{"price": 0, "priceMethod": "reported-price"}]}, 50, "price set when the run ends (50% off)"),
    ({"dynamicprice": [{"price": 0, "priceMethod": "reported-price"}]}, 100, "free (100% off)"),
    ({"dynamicprice": "", "approximatelycost": 0.0024}, 100, "free (100% off)"),
    ({"dynamicprice": [{"price": 0.06, "priceMethod": "per-run"}]}, None, "$0.06 per run"),
])
def test_badge_of_a_discounted_model(priced, discount, expected):
    model = catalog.compact_model({"cleanslugowner": "wiro", "cleanslugproject": "offer", "discount": discount, **priced})
    assert badges([model], [spec("WiroRunModel", "wiro/offer")]) == [expected]


@pytest.mark.parametrize(("sizes", "expected"), [
    ("1024x1024;1920x1080;1080x1920", "$0.177 per run"),
    ("1200x628, 1080x1080,", "$0.118 per run"),
    (["1200x628", "1080x1080"], "$0.118 per run"),
    ("1200x628", "$0.059 per output file"),
])
def test_smart_resize_makes_one_file_for_each_size(sizes, expected):
    model = catalog.compact_model({"cleanslugowner": "wiro", "cleanslugproject": "smart-resize",
                                   "dynamicprice": [{"price": 0.059, "priceMethod": "per-output-file"}]})
    assert badges([model], [spec("WiroRunModel", "wiro/smart-resize", typed={"targetSizes": sizes})]) == [expected]


def test_badge_is_the_bill_for_every_way_to_connect_input_images():
    model = gpt_image(1, 0.1)
    catalog.set_for_tests([model])
    options = {option["inputs"]["quality"]: option for option in model["price"]}

    def bill(node: str, widgets: dict, files: dict) -> float:
        values, uploads = sent_by(node, widgets, files)
        option = options[values.get("quality", "low")]
        images = sum(upload.field == "inputImage" for upload in uploads)
        return round((option["price"] + images * option["input"]) * int(values.get("samples", 1)), 6)

    specs, expected = [], []
    files = price_tables([model], [], nodes.FIXED_NODE_MODELS)["models"][GPT]["files"]
    assert set(files) == {"WiroTextToImage", "WiroImageEdit", "WiroRunModel", GPT_NODE}
    for node, inputs in files.items():
        needed = {name for name, (_, _, must) in inputs.items() if must}
        for combo in itertools.product([LEFT_OUT, LIVE, *UNSURE], repeat=len(inputs)):
            plugged = {name: source for name, source in zip(inputs, combo) if source is not LEFT_OUT}
            sure = {name for name, source in plugged.items() if source == LIVE} | needed
            batches = [[(name, size) for size in ([] if name in sure else [None])
                        + ([1, 2] if name in plugged or name in needed else [])] for name in inputs]
            for quality, samples in (("low", 1), ("low", 3), ("high", 2)):
                picked = {"quality": quality, "samples": samples}
                shown = spec(node, GPT, plugged, **({"typed": picked} if node == "WiroRunModel" else picked))
                bills = {bill(node, shown["widgets"], {name: size for name, size in batch if size})
                         for batch in itertools.product(*batches)}
                unit = "per run" if samples > 1 else "per output file"
                specs.append(shown)
                expected.append(f"${min(bills):.2f} {unit}" if len(bills) == 1 else f"from ${min(bills):.2f}")
    wrong = [case for case in zip(specs, badges([model], specs), expected) if case[1] != case[2]]
    assert not wrong[:3], f"{len(wrong)} of {len(specs)} badges"


def test_first_option_that_fits_is_billed_when_none_counts_files():
    def option(price: float, **inputs: str) -> dict:
        return {"inputs": inputs, "price": price, "method": "per-run"}

    fixed = next(node for node, slug in nodes.FIXED_NODE_MODELS.items() if slug == "google/nano-banana-pro")
    model = {"slug": "google/nano-banana-pro", "params": [
        {"id": "resolution", "type": "select", "default": "1K", "options": ["1K", "2K", "4K"]},
        {"id": "quality", "type": "select", "default": "high", "options": ["low", "high"]},
    ], "price": [option(0.01, resolution="1K"), option(0.02, resolution="1K", quality="high"), option(0.04)]}
    assert badges([model], [
        {"type": fixed, "widgets": {"resolution": "1K", "quality": "high"}, "inputs": {}},
        {"type": fixed, "widgets": {"resolution": "2K", "quality": "high"}, "inputs": {}},
        {"type": fixed, "widgets": {"resolution": "", "quality": "low"}, "inputs": {}},  # blank: runs at 1K
        {"type": fixed, "widgets": {"resolution": "2K", "quality": "high"}, "inputs": {"resolution": LIVE}},
        spec("WiroRunModel", model["slug"]),
        spec("WiroRunModel", model["slug"], typed={"resolution": "4K"}),
    ]) == ["$0.01 per run", "$0.04 per run", "$0.01 per run", "from $0.01", "$0.01 per run", "$0.04 per run"]


def test_connecting_an_image_replaces_the_paid_badge():
    node = {**spec("WiroTextToImage", QWEN), "cost": 0.03, "connect": {"model.input_image": LIVE}}
    assert badges([MODELS[QWEN]], [node]) == [["paid $0.03", "$0.05 per run"]]


def test_the_badge_after_a_run_names_a_list_price():
    node = {**spec("WiroTextToImage", QWEN), "cost": 0.03, "listed": True, "connect": {}}
    assert badges([MODELS[QWEN]], [node]) == [["list price $0.03"] * 2]


def test_wan_makes_at_most_four_separate_images():
    model = catalog.compact_model({
        "cleanslugowner": "alibaba", "cleanslugproject": "wan-2-7-image", "categories": ["text-to-image"],
        "dynamicprice": [{"inputs": {}, "price": 0.03, "priceMethod": "per-output-file"}],
        "parameters": [{"items": [
            {"id": "prompt", "type": "textarea", "required": True},
            {"id": "samples", "type": "number", "defaultvalue": "1", "minvalue": "1", "maxvalue": "12"},
            {"id": "enableSequential", "type": "select", "defaultvalue": "false",
             "options": [{"value": "false"}, {"value": "true"}]},
        ]}],
    })
    typed = [{"samples": 8}, {"samples": 8, "enableSequential": "false"}, {"samples": 8, "enableSequential": "true"},
             {"samples": 3}]
    assert badges([model], [spec("WiroRunModel", model["slug"], typed=settings) for settings in typed]) == [
        "$0.12 per run", "$0.12 per run", "$0.24 per run", "$0.09 per run"]
