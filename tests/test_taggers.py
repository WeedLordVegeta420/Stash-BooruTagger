"""The model loaders (app/taggers.py) without downloading a model: the input each kind of model is
given, and how Camie Tagger's tags are read."""
import json

import numpy as np
import pytest
from PIL import Image

from app import taggers


def picture(w=40, h=20, color=(200, 10, 30)) -> Image.Image:
    return Image.new("RGB", (w, h), color)


class Session:
    """Stands in for an ONNX Runtime session."""

    def __init__(self, shape, outputs=None):
        self.shape, self.outputs = shape, outputs

    def get_inputs(self):
        return [type("I", (), {"name": "input", "shape": self.shape})()]

    def get_providers(self):
        return ["CPUExecutionProvider"]

    def run(self, names, feed):
        return [self.outputs(feed["input"])]


@pytest.fixture
def files(tmp_path, monkeypatch):
    written = {}

    def download(repo, filename, revision=None):
        written.setdefault("revisions", set()).add(revision)
        return str(tmp_path / filename)  # (a model in a repo's folder: under that folder)

    monkeypatch.setattr(taggers, "_download", download)
    (tmp_path / "selected_tags.csv").write_text("tag_id,name,category,count\n0,general,9,1\n1,long_hair,0,1\n2,rem_(re:zero),4,1\n")
    meta = {"dataset_info": {"tag_mapping": {
        "idx_to_tag": {"0": "rating_explicit", "1": "1girl", "2": "re:zero", "3": "rem_(re:zero)", "4": "some_artist",
                       "5": "year_2020", "6": "commentary"},
        "tag_to_category": {"rating_explicit": "rating", "1girl": "general", "re:zero": "copyright",
                            "rem_(re:zero)": "character", "some_artist": "artist", "year_2020": "year",
                            "commentary": "meta"}}}}
    (tmp_path / "camie-tagger-v2-metadata.json").write_text(json.dumps(meta))
    query = tmp_path / "models" / "DanbooruTagQuery_b16_448x448"
    query.mkdir(parents=True)
    (query / "tag_to_id.json").write_text(json.dumps({"1girl": 1, "blue_archive": 2, "yuuka_(blue_archive)": 0}))
    (query / "tag_category.json").write_text(json.dumps({"1girl": 0, "blue_archive": 3, "yuuka_(blue_archive)": 4}))
    return written


def test_wd_models_get_their_input_in_their_own_layout(files, monkeypatch):
    info = taggers.ModelInfo("x", "X", "wd", "someone/x", "abc123")
    monkeypatch.setattr(taggers, "_onnx_session", lambda path: Session([None, 448, 448, 3]))
    old = taggers.WDTagger(info).preprocess(picture())
    assert old.shape == (448, 448, 3) and old[224, 224].tolist() == [30.0, 10.0, 200.0]  # BGR, 0..255
    assert old[0, 0].tolist() == [255.0, 255.0, 255.0]                                    # padded white

    monkeypatch.setattr(taggers, "_onnx_session", lambda path: Session(["batch_size", 3, 448, 448]))
    tagger = taggers.WDTagger(info)
    new = tagger.preprocess(picture())
    assert new.shape == (3, 448, 448)                                                    # channels first
    assert np.allclose(new[:, 224, 224], [30 / 127.5 - 1, 10 / 127.5 - 1, 200 / 127.5 - 1])  # BGR, -1..1
    assert np.allclose(new[:, 0, 0], 1.0)
    assert tagger.names == ["general", "long_hair", "rem_(re:zero)"]
    assert tagger.categories == [taggers.RATING, taggers.GENERAL, taggers.CHARACTER]
    assert files["revisions"] == {"abc123"}  # a pinned model is downloaded at its revision


def test_camie_reads_its_tags_and_leaves_out_artists_years_and_meta(files, monkeypatch):
    logits = np.array([[5.0, 4.0, 3.0, 2.0, 6.0, 6.0, 6.0]], dtype=np.float32)
    monkeypatch.setattr(taggers, "_onnx_session", lambda path: Session(["batch_size", 3, 512, 512], lambda x: logits))
    tagger = taggers.CamieTagger(taggers.MODELS["camie-tagger-v2"])
    assert tagger.names[:4] == ["explicit", "1girl", "re:zero", "rem_(re:zero)"]  # rating_explicit -> explicit
    x = tagger.preprocess(picture())
    assert x.shape == (3, 512, 512)
    assert np.allclose(x[:, 0, 0], (np.array([124, 116, 104]) / 255 - tagger.MEAN) / tagger.STD)  # the padding
    assert np.allclose(x[:, 256, 256], (np.array([200, 10, 30]) / 255 - tagger.MEAN) / tagger.STD)
    out = taggers.predict_arrays(tagger, [x])[0]
    assert [(r["name"], r["category"]) for r in out] == [
        ("explicit", "rating"), ("1girl", "general"), ("re:zero", "general"), ("rem_(re:zero)", "character")]
    assert out[0]["score"] == round(float(1 / (1 + np.exp(-5))), 4)  # its scores are logits: made probabilities


def test_danbooru_tag_query_reads_its_tags_from_its_folder(files, monkeypatch):
    logits = np.array([[3.0, 0.0, -2.0]], dtype=np.float32)
    monkeypatch.setattr(taggers, "_onnx_session", lambda path: Session(["batch_size", 3, 448, 448], lambda x: logits))
    tagger = taggers.TagQueryTagger(taggers.MODELS["danbooru-tag-query-b16"])
    assert tagger.names == ["yuuka_(blue_archive)", "1girl", "blue_archive"]
    assert tagger.categories == [taggers.CHARACTER, taggers.GENERAL, taggers.GENERAL]  # a series: a tag
    x = tagger.preprocess(picture())
    assert x.shape == (3, 448, 448) and np.allclose(x[:, 0, 0], -tagger.MEAN / tagger.STD)  # padded black
    out = taggers.predict_arrays(tagger, [x])[0]
    assert [r["name"] for r in out] == ["yuuka_(blue_archive)", "1girl", "blue_archive"]
    assert out[1]["score"] == 0.5


def test_the_models_offered_and_deepdanbooru_gone(settings):
    assert {"wd-eva02-tagger-2026-canary", "camie-tagger-v2", "danbooru-tag-query-l16", "danbooru-tag-query-b16"} <= set(taggers.MODELS)
    assert all(m.revision for m in taggers.MODELS.values() if m.kind != "wd" or "canary" in m.key)
    assert not {"deepdanbooru", "wd-convnext-tagger-v3", "wd-vit-large-tagger-v3"} & set(taggers.MODELS)
    assert "wd-swinv2-tagger-v3" in taggers.MODELS


def test_a_saved_choice_of_deepdanbooru_goes_back_to_the_default(tmp_path):
    from app import config
    for gone in ("deepdanbooru", "wd-convnext-tagger-v3"):
        config.CONFIG_PATH.write_text(json.dumps({"model": gone, "threshold": 0.4}))
        config._settings = None
        s = config.get_settings()
        assert s.model == config.Settings().model and s.threshold == 0.4


def test_danbooru_tag_query_runs_one_image_at_a_time_in_jobs():
    assert all(taggers.MODELS[k].batch == 1 for k in ("danbooru-tag-query-l16", "danbooru-tag-query-b16"))
    assert taggers.MODELS["pixai-tagger-v1"].batch == 4
    assert all(m.batch == 8 for m in taggers.MODELS.values() if m.kind not in ("tagquery", "pixai"))
    assert set(taggers.SUGGESTED) == set(taggers.MODELS)


def test_pixai_reads_its_tags_and_leaves_out_styles_and_meta(files, monkeypatch, tmp_path):
    (tmp_path / "selected_tags.csv").write_text(
        "tag_id,name,category,count\n0,1girl,0,0\n1,hatsune_miku,4,0\n2,vocaloid,3,0\n3,some_artist,1,0\n"
        "4,highres,5,0\n5,rating:e,9,0\n")
    probs = np.array([[0.9, 0.8, 0.7, 0.95, 0.95, 0.6]], dtype=np.float32)
    monkeypatch.setattr(taggers, "_onnx_session", lambda path: Session(["batch", 3, 1008, 1008], lambda x: probs))
    tagger = taggers.PixAITagger(taggers.MODELS["pixai-tagger-v1"])
    assert tagger.names[5] == "explicit"  # rating:e -> explicit
    x = tagger.preprocess(picture())
    assert x.shape == (3, 1008, 1008) and np.allclose(x[:, 0, 0], -1.0)  # padded black, -1..1
    assert np.allclose(x[:, 504, 504], [200 / 127.5 - 1, 10 / 127.5 - 1, 30 / 127.5 - 1], atol=0.01)
    out = taggers.predict_arrays(tagger, [x])[0]
    assert [(r["name"], r["category"]) for r in out] == [
        ("1girl", "general"), ("hatsune_miku", "character"), ("vocaloid", "general"), ("explicit", "rating")]
    assert out[0]["score"] == 0.9  # its scores are probabilities already
    assert files["revisions"] == {taggers.MODELS["pixai-tagger-v1"].revision}
