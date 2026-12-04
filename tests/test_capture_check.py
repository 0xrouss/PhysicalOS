import json

from vision_helpers import jpeg, scene

from physical_os.capture_check import NO_MARKER, check_image, collect, main
from physical_os.markers import render_view_image
from physical_os.verification import Reason, load_fixture

FIXTURE = load_fixture("three_faces_v1")


def write(tmp_path, name, data):
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def test_expected_view_found_is_ok(tmp_path):
    p = write(tmp_path, "side.jpg", render_view_image(FIXTURE, "side"))
    r = check_image(p, FIXTURE, "side", annotate_dir=tmp_path / "out")
    assert r.status == "OK" and r.detected == (11,)
    assert r.smallest_marker_px > 100
    assert (tmp_path / "out" / "side.jpg").exists()


def test_wrong_face_is_bad(tmp_path):
    p = write(tmp_path, "front.jpg", render_view_image(FIXTURE, "front"))
    r = check_image(p, FIXTURE, "back")
    assert r.status == "BAD" and r.reason is Reason.WRONG_MARKER


def test_expected_no_marker(tmp_path):
    empty = write(tmp_path, "empty.jpg", jpeg(scene(10)[:, :40]))
    assert check_image(empty, FIXTURE, NO_MARKER).status == "OK"
    marked = write(tmp_path, "marked.jpg", render_view_image(FIXTURE, "front"))
    assert check_image(marked, FIXTURE, NO_MARKER).status == "BAD"


def test_unknown_expectation_is_info(tmp_path):
    p = write(tmp_path, "x.jpg", render_view_image(FIXTURE, "front"))
    assert check_image(p, FIXTURE, None).status == "INFO"


def test_corrupt_file_is_bad(tmp_path):
    p = write(tmp_path, "bad.jpg", b"\xff\xd8nope")
    assert check_image(p, FIXTURE, None).status == "BAD"


def test_manifest_drives_directory_run(tmp_path, capsys):
    write(tmp_path, "pinecone-01/front_1.jpg", render_view_image(FIXTURE, "front"))
    write(tmp_path, "pinecone-02/back_1.jpg", render_view_image(FIXTURE, "back"))
    (tmp_path / "manifest.json").write_text(
        json.dumps({"samples": {"pinecone-01/front_1.jpg": "front", "pinecone-02/back_1.jpg": "back"}})
    )
    assert len(collect(tmp_path)) == 2
    assert main([str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert out.count("OK") == 2


def test_cli_exit_code_reports_failures(tmp_path):
    p = write(tmp_path, "front.jpg", render_view_image(FIXTURE, "front"))
    assert main([str(p), "--view", "side"]) == 1


def test_annotated_copies_keep_device_folders(tmp_path):
    src = tmp_path / "samples"
    write(src, "pinecone-01/front_1.jpg", render_view_image(FIXTURE, "front"))
    write(src, "pinecone-02/front_1.jpg", render_view_image(FIXTURE, "front"))
    out = tmp_path / "out"
    assert main([str(src), "--annotate", str(out)]) == 0
    assert (out / "pinecone-01" / "front_1.jpg").exists()
    assert (out / "pinecone-02" / "front_1.jpg").exists()


def test_manifest_fixture_id_is_used(tmp_path, monkeypatch):
    import physical_os.capture_check as cc

    seen = []
    monkeypatch.setattr(cc, "load_fixture", lambda fid: seen.append(fid) or FIXTURE)
    write(tmp_path, "a.jpg", render_view_image(FIXTURE, "front"))
    (tmp_path / "manifest.json").write_text(json.dumps({"fixture_id": "other_v2", "samples": {"a.jpg": "front"}}))
    main([str(tmp_path)])
    assert seen == ["other_v2"]
