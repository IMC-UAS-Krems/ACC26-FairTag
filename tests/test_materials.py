import pytest

from fairtag import materials
from fairtag.materials import MaterialWeightsError, load_material_weights, normalise


def test_default_file_matches_checkpoint1_table():
    w = load_material_weights()
    assert w.value("linen") == 9
    assert w.value("Organic Cotton") == 8
    assert w.value("wool") == 8
    assert w.value("cotton") == 6
    assert w.value("recycled-polyester") == 5
    assert w.value("viscose") == 4
    assert w.value("polyester") == 3
    assert w.value("acrylic") == 2
    assert w.value("elastane") == 2


@pytest.mark.parametrize("raw", ["Organic Cotton", " organic-cotton ", "ORGANIC_COTTON"])
def test_normalise(raw):
    assert normalise(raw) == "organic_cotton"


def test_unknown_material_raises():
    w = load_material_weights()
    with pytest.raises(KeyError, match="kevlar"):
        w.value("kevlar")


def test_override_file(tmp_path):
    f = tmp_path / "w.yaml"
    f.write_text("materials:\n  Hemp: 7\n  cotton: 5.5\n")
    w = load_material_weights(f)
    assert w.value("hemp") == 7
    assert w.value("cotton") == 5.5


@pytest.mark.parametrize(
    "content",
    [
        "materials: {}\n",
        "just a string\n",
        "materials:\n  cotton: high\n",
        "materials:\n  cotton: true\n",
        "materials:\n  cotton: 11\n",
        "materials:\n  cotton: -1\n",
        "materials: [unclosed\n",
    ],
)
def test_invalid_files_are_rejected(tmp_path, content):
    f = tmp_path / "w.yaml"
    f.write_text(content)
    with pytest.raises(MaterialWeightsError):
        load_material_weights(f)


def test_missing_file_is_rejected(tmp_path):
    with pytest.raises(MaterialWeightsError):
        load_material_weights(tmp_path / "nope.yaml")


def test_get_material_weights_uses_env_override(tmp_path, monkeypatch):
    f = tmp_path / "w.yaml"
    f.write_text("materials:\n  silk: 10\n")
    monkeypatch.setenv("MATERIAL_WEIGHTS_FILE", str(f))
    materials.get_material_weights.cache_clear()
    try:
        assert materials.get_material_weights().value("silk") == 10
    finally:
        materials.get_material_weights.cache_clear()
