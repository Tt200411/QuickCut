"""tiny torch state + 显式构造桩；不是生产模型/语义质量实测。"""
import copy
from pathlib import Path
from types import SimpleNamespace

import pytest
import torch
import open_clip

from quickcut import experiment_ground_truth as gt
from quickcut.encoder import OpenClipEncoder, FallbackEncoder


class SyntheticTokenizer:
    def __init__(self):
        self.encoder = {"synthetic": 0}
        self.context_length = 2


def tiny_setup(tmp_path, monkeypatch):
    checkpoint = tmp_path / "tiny.pt"
    original = torch.nn.Linear(2, 2)
    torch.save(original.state_dict(), checkpoint)
    model = {"name": "synthetic-tiny", "pretrained": str(checkpoint),
             "checkpoint_sha256": "sha256:" + gt.file_identity(checkpoint)["sha256"],
             "tokenizer_id": "openclip:synthetic-tiny",
             "tokenizer_class": __name__ + ".SyntheticTokenizer"}
    protocol = {"encoder": "openclip", "model": model, "model_root": str(tmp_path)}
    monkeypatch.setenv("QUICKCUT_CLIP_MODEL", model["name"])
    monkeypatch.setenv("QUICKCUT_CLIP_PRETRAINED", model["pretrained"])
    monkeypatch.delenv("QUICKCUT_CLIP_TEXT_MODEL", raising=False)
    monkeypatch.delenv("QUICKCUT_CLIP_MODEL_REVISION", raising=False)
    instances = []

    def synthetic_init(self):
        self.model_name, self.pretrained = model["name"], model["pretrained"]
        self.checkpoint_hash = model["checkpoint_sha256"]
        self.model_revision = self.text_model = None
        self.dimension = 2
        self._model = torch.nn.Linear(2, 2)
        self._model.logit_bias = None
        self._tokenizer = SyntheticTokenizer()
        self._text_cache = {}
        instances.append(self)

    monkeypatch.setattr(OpenClipEncoder, "__init__", synthetic_init)
    return protocol, original, instances


def test_strict_reload_actual_installed_api_and_fresh_instance(tmp_path, monkeypatch):
    protocol, original, instances = tiny_setup(tmp_path, monkeypatch)
    real_load = open_clip.load_checkpoint
    calls = []

    def spy(model, path, *, strict):
        calls.append((model, path, strict))
        return real_load(model, path, strict=strict)

    monkeypatch.setattr(open_clip, "load_checkpoint", spy)
    instance, identity = gt.load_formal_encoder(protocol)
    second, second_identity = gt.load_formal_encoder(protocol)
    assert instance is not second and instances == [instance, second]
    assert all(path == str(Path(protocol["model"]["pretrained"]).resolve()) and strict is True for _, path, strict in calls)
    assert identity == second_identity
    assert identity["loaded_state_sha256"] == gt.loaded_state_sha256(original)
    assert identity["load_method"] == "open_clip.load_checkpoint(strict=True)"
    assert identity["checkpoint_sha256"] == protocol["model"]["checkpoint_sha256"]
    assert identity["missing_keys"] == identity["unexpected_keys"] == []
    assert identity["packages"]["open_clip_torch"]
    with torch.no_grad():
        instance._model.weight.add_(1)
    with pytest.raises(ValueError, match="state drift"):
        gt.encoder_identity(instance, protocol)


@pytest.mark.parametrize("change", ["missing", "unexpected", "shape"])
def test_actual_strict_incompatible_checkpoint_has_specific_error(tmp_path, monkeypatch, change):
    protocol, original, _ = tiny_setup(tmp_path, monkeypatch)
    state = original.state_dict()
    if change == "missing":
        state.pop("bias")
    elif change == "unexpected":
        state["alien"] = torch.ones(1)
    else:
        state["weight"] = torch.ones(3, 3)
    torch.save(state, protocol["model"]["pretrained"])
    protocol["model"]["checkpoint_sha256"] = "sha256:" + gt.file_identity(Path(protocol["model"]["pretrained"]))["sha256"]
    with pytest.raises(ValueError, match="strict checkpoint reload failed") as error:
        gt.load_formal_encoder(protocol)
    assert {"missing": "Missing key", "unexpected": "Unexpected key", "shape": "size mismatch"}[change] in str(error.value)


@pytest.mark.parametrize("change", ["checkpoint", "tokenizer", "package", "environment", "bad_return", "missing_keys", "unexpected_keys"])
def test_reload_rejects_drift_and_unverifiable_return(tmp_path, monkeypatch, change):
    protocol, _, instances = tiny_setup(tmp_path, monkeypatch)
    real_load = open_clip.load_checkpoint

    def changed(model, path, *, strict):
        result = real_load(model, path, strict=strict)
        if change == "checkpoint":
            with Path(path).open("ab") as stream:
                stream.write(b"drift")
        elif change == "tokenizer":
            instances[-1]._tokenizer.encoder["drift"] = 2
        elif change == "package":
            monkeypatch.setattr(gt, "version", lambda name: "changed")
        elif change == "environment":
            monkeypatch.setenv("QUICKCUT_CLIP_MODEL", "changed")
        elif change == "bad_return":
            return {}
        elif change in {"missing_keys", "unexpected_keys"}:
            return SimpleNamespace(missing_keys=["weight"] if change == "missing_keys" else [],
                                   unexpected_keys=["alien"] if change == "unexpected_keys" else [])
        return result

    monkeypatch.setattr(open_clip, "load_checkpoint", changed)
    with pytest.raises(ValueError):
        gt.load_formal_encoder(protocol)


def test_mock_never_accepted_as_production_encoder(tmp_path, monkeypatch):
    protocol, _, _ = tiny_setup(tmp_path, monkeypatch)
    with pytest.raises(ValueError, match="fallback/mock"):
        gt.encoder_identity(FallbackEncoder(), protocol)


def test_state_digest_tracks_dtype_shape_buffers_and_values():
    class State:
        def __init__(self, state):
            self.state = state

        def state_dict(self):
            return self.state

    state = {"b": torch.arange(4, dtype=torch.float32), "a": torch.tensor(1, dtype=torch.int64)}
    initial = gt.loaded_state_sha256(State(state))
    assert initial == gt.loaded_state_sha256(State(dict(reversed(list(state.items())))))
    for replacement in (state["b"].double(), state["b"].reshape(2, 2), state["b"] + 1):
        assert gt.loaded_state_sha256(State({**state, "b": replacement})) != initial
    assert gt.loaded_state_sha256(State({**state, "buffer": torch.zeros(1, dtype=torch.bfloat16)})) != initial


def test_tokenizer_files_checked_before_and_after(tmp_path, monkeypatch):
    protocol, _, _ = tiny_setup(tmp_path, monkeypatch)
    directory = tmp_path / "tokenizer"
    directory.mkdir()
    vocab = directory / "vocab.json"
    vocab.write_text('{"synthetic": 0}')
    protocol["model"].update(text_model=str(directory), tokenizer_id=str(directory))
    monkeypatch.setenv("QUICKCUT_CLIP_TEXT_MODEL", str(directory))
    original_init = OpenClipEncoder.__init__

    def init(self):
        original_init(self)
        self.text_model = str(directory)

    monkeypatch.setattr(OpenClipEncoder, "__init__", init)
    real_load = open_clip.load_checkpoint

    def load(model, path, *, strict):
        result = real_load(model, path, strict=strict)
        vocab.write_text('{"different": 0}')
        return result

    monkeypatch.setattr(open_clip, "load_checkpoint", load)
    with pytest.raises(ValueError, match="file drift"):
        gt.load_formal_encoder(protocol)
