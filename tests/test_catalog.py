import gzip
import json
import subprocess
from pathlib import Path

from wiro_comfyui import catalog, extra_nodes, roles

ROOT = Path(__file__).resolve().parents[1]

TOOL = {
    "cleanslugowner": "openai",
    "cleanslugproject": "gpt-image-2",
    "title": "GPT Image 2 \u2014 edits",
    "categories": ["text-to-image", "image-editing"],
    "taskstat": {"runcount": "174626"},
    "cps": "0.000000000000",
    "quegroupcps": "0",
    "approximatelycost": 0,
    "dynamicprice": json.dumps([{"inputs": {"quality": "low"}, "price": 0.006, "priceMethod": "per-run"}]),
    "parameters": [{"items": [
        {"id": "inputImage", "type": "combinefileinput", "maxinputlength": 16, "label": "Input Images"},
        {"id": "prompt", "type": "textarea", "defaultvalue": "a long sample prompt \u2014 with a dash", "required": True},
        {"id": "quality", "type": "select", "defaultvalue": "low", "options": [{"value": "low"}, {"value": "high"}]},
        {"id": "style", "type": "selectwithcover", "defaultvalue": "a", "options": [{"value": "a", "cover": "x.png"}]},
        {"id": "samples", "type": "number", "defaultvalue": "1", "minvalue": "1", "maxvalue": "10", "incrementby": "1"},
        {"id": "tags", "type": "multiselect", "defaultvalue": ""},
    ]}],
}


def test_compact_model():
    model = catalog.compact_model(TOOL)
    assert model["slug"] == "openai/gpt-image-2"
    assert "\u2014" not in model["title"]
    assert model["runs"] == 174626
    assert model["cps"] is None and model["approx"] is None
    assert model["price"] == [{"inputs": {"quality": "low"}, "price": 0.006, "method": "per-run"}]
    params = {p["id"]: p for p in model["params"]}
    assert set(params) == {"inputImage", "prompt", "quality", "style", "samples", "tags"}
    assert params["inputImage"]["max_files"] == 16
    assert params["prompt"]["default"] == ""  # sample prompts are not kept
    assert params["style"]["type"] == "select" and params["style"]["options"] == ["a"]
    assert params["samples"]["min"] == 1 and params["samples"]["max"] == 10
    assert params["tags"]["type"] == "multiselect" and params["tags"]["default"] == ""


def test_multiselect_is_kept_with_its_default():
    # Gemini 3.8 Flash TTS: a required voice, options as {value, text}, the default a string.
    voice = catalog.compact_param({
        "id": "voice", "type": "multiselect", "required": True, "defaultvalue": "achernar",
        "options": [{"value": "achernar", "text": "Achernar Female"}, {"value": "achird", "text": "Achird Male"}],
    })
    assert voice["type"] == "multiselect" and voice["required"] is True
    assert voice["default"] == "achernar" and voice["options"] == ["achernar", "achird"]
    # The song and dialogue models: options as {id, name}, the default a list.
    speakers = catalog.compact_param({
        "id": "speakers", "type": "multiselect", "required": True, "defaultvalue": ["v2/en_speaker_9", "v2/en_speaker_1"],
        "options": [{"id": "v2/en_speaker_1", "name": "Speaker 1"}, {"id": "v2/en_speaker_9", "name": "Speaker 9"}],
    })
    assert speakers["default"] == "v2/en_speaker_9,v2/en_speaker_1"
    assert speakers["options"] == ["v2/en_speaker_1", "v2/en_speaker_9"]


def test_snapshot_keeps_required_multiselect_settings():
    # Before 1.2.2 the voice of Gemini 3.8 Flash TTS was dropped, so its runs were refused as missing a voice.
    models = {m["slug"]: m for m in json.load(gzip.open(catalog.SNAPSHOT, "rt", encoding="utf-8"))}
    params = {p["id"]: p for p in models["google/gemini-3-8-flash-tts"]["params"]}
    assert params["voice"]["type"] == "multiselect" and params["voice"]["required"] is True
    assert params["voice"]["default"] in params["voice"]["options"]


def test_file_limit_comes_from_maxinputlength():
    capped = catalog.compact_param({"id": "inputImage", "type": "combinefileinput", "maxinputlength": 4})
    assert capped["max_files"] == 4
    misspelled = catalog.compact_param({"id": "inputImage", "type": "combinefileinput", "maxinput" + "lenght": 4})
    assert misspelled["max_files"] is None  # the old name is not read


def test_no_misspelled_maxinputlength():
    # Wiro's catalog names the file limit maxinputlength; no tracked file may bring back the old
    # misspelling, the gzipped catalog snapshot included.
    needle = ("maxinput" + "lenght").encode()
    names = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    found = []
    for path in (ROOT / name for name in names.split("\0") if name):
        if not path.is_file():
            continue
        data = path.read_bytes()
        if path.suffix == ".gz":
            data = gzip.decompress(data)
        if needle in data.lower():
            found.append(str(path.relative_to(ROOT)))
    assert not found, f"the misspelled file limit name is back in {found}"


def test_gpu_priced_model_and_realtime_skip():
    gpu = dict(TOOL, dynamicprice="", cps="0", quegroupcps="0.0006", approximatelycost=0.0012082)
    model = catalog.compact_model(gpu)
    assert model["price"] == [] and model["cps"] == 0.0006 and model["approx"] == 0.001208
    assert catalog.compact_model(dict(TOOL, categories=["realtime-tts"])) is None
    assert catalog.compact_model({"cleanslugowner": "x"}) is None


def test_a_discount_is_kept_in_percent():
    kept = [catalog.compact_model(dict(TOOL, discount=value))["discount"] for value in (60, "12.5", 100, 0, None, "", 150)]
    assert kept == [60, 12.5, 100, None, None, None, None]


def test_compact_llm_model():
    model = catalog.compact_llm_model({
        "id": "openai/gpt-6-luna", "display_name": "(Wiro) GPT 6 Luna",
        "capabilities": {"endpoints": ["chat", "responses"], "input_modalities": ["text", "image"]},
        "pricing": {"prompt": "0.00000005", "completion": "0.0000004"}, "max_tokens": 128000,
    })
    assert model == {"id": "openai/gpt-6-luna", "name": "(Wiro) GPT 6 Luna", "image": True,
                     "endpoints": ["chat", "responses"], "prompt": 5e-08, "completion": 4e-07, "max_tokens": 128000}


# Every price method id the Wiro AI catalog serves.
PRICE_METHODS = {
    "per-run", "per-run-second", "per-output-file", "per-total-token", "per-output-megapixel",
    "per-input-character", "per-input-audio-second", "per-input-video-second", "per-output-video-second",
    "per-realtime-turn", "reported-price",
}


def test_snapshot_ships_with_the_pack():
    models = json.load(gzip.open(catalog.SNAPSHOT, "rt", encoding="utf-8"))
    assert len(models) > 300
    assert {p["method"] for m in models for p in m["price"]} <= PRICE_METHODS
    for spec in roles.CATEGORY_SPECS:
        picked = roles.models_for(spec, models)
        assert picked, spec["node"]
        assert picked[0][0]["slug"] == spec["default"], spec["node"]
    llm = json.load(open(catalog.LLM_SNAPSHOT, encoding="utf-8"))
    # The Wiro LLM node's default model is in the list that ships with the pack.
    assert any(m["id"] == extra_nodes.DEFAULT_LLM for m in llm)


# Models Wiro retires on 2026-12-14 and 2026-12-17. The shipped menus do not offer them and no node starts on one.
RETIRED = {
    "wiroai/flux-upscaler", "black-forest-labs/flux-1-fill-dev", "fireredteam/firered-image-edit",
    "google/gemini-3-1-tts", "google/gemini-2-5-tts",
}


def test_snapshot_offers_no_retired_model():
    models = json.load(gzip.open(catalog.SNAPSHOT, "rt", encoding="utf-8"))
    assert not RETIRED.intersection(m["slug"] for m in models)
    assert not RETIRED.intersection(spec["default"] for spec in roles.CATEGORY_SPECS)


def test_a_cache_saved_before_the_rename_is_not_read(monkeypatch, tmp_path):
    # A 1.1.1 install that runs after Wiro's rename reads no file limits and saves catalog-v3.json.
    stale = [dict(catalog.compact_model(TOOL), slug="old/model")]
    (tmp_path / "catalog-v3.json").write_text(json.dumps(stale), encoding="utf-8")
    monkeypatch.setattr(catalog, "_cache_dir", lambda: str(tmp_path))
    models, age = catalog._load(catalog.CATALOG_CACHE, catalog.SNAPSHOT)
    assert age is None, "the shipped snapshot is used, and a refresh follows"
    assert models and all(m["slug"] != "old/model" for m in models)


def test_start_uses_the_snapshot_offline(monkeypatch):
    monkeypatch.setattr(catalog, "_started", False)
    monkeypatch.setattr(catalog, "_refreshing", False)
    monkeypatch.setattr(catalog, "_cache_dir", lambda: None)
    started = []
    monkeypatch.setattr(catalog.threading, "Thread", lambda **kw: type("T", (), {"start": lambda self: started.append(kw)})())
    catalog.start()
    assert len(catalog.models()) > 300 and catalog.llm_models()
    assert catalog.model("openai/gpt-image-2") is not None
    assert started  # a refresh was scheduled because the snapshot has no age
    catalog.start()  # idempotent
    assert len(started) == 1
    assert not catalog.is_current()  # a discount may have ended since the pack shipped


def test_an_old_copy_is_fetched_again_and_only_then(monkeypatch):
    threads, fetched = [], []

    class Thread:
        def __init__(self, target, **_kwargs):
            threads.append(target)

        def start(self):
            pass

    monkeypatch.setattr(catalog.threading, "Thread", Thread)
    monkeypatch.setattr(catalog, "_refreshing", False)
    monkeypatch.setattr(catalog, "_cache_dir", lambda: None)
    monkeypatch.setattr(catalog, "fetch_catalog", lambda: fetched.append("catalog") or [catalog.compact_model(TOOL)])
    now = catalog.time.time()
    catalog._set_models([], now - catalog.REFRESH_AFTER - 1)
    catalog._set_llm_models([], now)
    assert not catalog.is_current()
    catalog.refresh_old()
    catalog.refresh_old()  # one at a time
    assert len(threads) == 1
    threads[0]()
    assert fetched == ["catalog"] and catalog.is_current() and catalog.models()
    catalog.refresh_old()  # nothing is old now
    assert len(threads) == 1
    catalog.set_for_tests([])
