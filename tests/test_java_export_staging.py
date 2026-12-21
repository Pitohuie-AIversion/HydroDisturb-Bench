from pathlib import Path

import pytest

from hydro_disturb_bench.comsol_java import bridge


def test_java_export_preserves_class_name_and_stages(tmp_path, monkeypatch):
    src = tmp_path / "input.mph"
    src.write_bytes(b"source")
    dest = tmp_path / "Channel.java"
    staged = []

    def fake_bridge(args, **kwargs):
        assert args[0] == "export-to-java"
        path = Path(args[2])
        assert path.name == dest.name
        assert path.parent.resolve() != dest.parent.resolve()
        staged.append(path)
        path.write_text("public class Channel {}", encoding="utf8")
        return {"status": "SUCCESS"}

    monkeypatch.setattr(bridge, "_run_bridge", fake_bridge)
    result = bridge.export_to_java_command(src, dest)
    assert result["output_sha256"] == bridge.compute_file_hash(dest)
    assert result["source_sha256"] == bridge.compute_file_hash(src)
    assert not staged[0].parent.exists()
    assert dest.read_text() == "public class Channel {}"
    with pytest.raises(FileExistsError):
        bridge.export_to_java_command(src, dest)
    with pytest.raises(bridge.InvalidParameterError):
        bridge.export_to_java_command(src, tmp_path / "Channel.mph.java")
    assert len(staged) == 2
