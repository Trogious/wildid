"""`wildid PATH --server`: the command line as a client of the local server. A real server on
127.0.0.1 with the fake classifier; no model, no network beyond the loopback."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from PIL import Image
from test_cli import fake  # noqa: F401 - the fixture that stands in for the model loader
from test_client import Running

from wildid.cli import _render_block, main
from wildid.detector import Detection, crop_line
from wildid.output import Prediction, block_from_result, candidates_from_document
from wildid.pipeline import CropInfo, FileResult, OpinionInfo
from wildid.results import file_result_dict
from wildid.speciesnet import Label, compare, opinion_line


@pytest.fixture
def server(isolated_cache, fake):  # noqa: F811
    running = Running()
    yield running
    running.stop()


def test_a_single_file_prints_what_the_local_run_prints(server, fake, bear_jpg, capsys):  # noqa: F811
    assert main([str(bear_jpg)]) == 0
    local = capsys.readouterr().out
    assert main([str(bear_jpg), "--server"]) == 0
    through_server = capsys.readouterr().out
    assert through_server == local
    assert through_server.splitlines()[2] == "bear.jpg" and len(through_server.splitlines()) == 8


def test_a_folder_goes_in_chunks_with_its_failures_listed(server, tmp_path, capsys):
    for i in range(30):
        Image.new("RGB", (32, 24), (i, i, i)).save(tmp_path / f"{i:02d}.jpg")
    (tmp_path / "sub").mkdir()
    Image.new("RGB", (32, 24)).save(tmp_path / "sub" / "deep.png")
    (tmp_path / "15.jpg").write_bytes(b"\xff\xd8broken")
    assert main([str(tmp_path), "--server"]) == 0
    captured = capsys.readouterr()
    lines = captured.out.splitlines()
    labels = [line for line in lines[2:] if not line.startswith(" ")]
    assert len(labels) == 30 and labels[0] == "00.jpg" and labels[-1] == "sub/deep.png"
    assert "15.jpg" not in labels
    assert sum(1 for line in lines if line.startswith("  1. ")) == 30  # top 3 each, in order
    assert "1 file(s) could not be loaded:" in captured.err and "15.jpg" in captured.err
    assert sum(call[0] for call in server.state.classifiers["bioclip-2"].calls) == 30


def test_json_is_one_document_for_all_chunks(server, tmp_path, capsys):
    for i in range(26):
        Image.new("RGB", (32, 24)).save(tmp_path / f"{i:02d}.jpg")
    out = tmp_path / "out" / "run.json"
    assert main([str(tmp_path), "--server", "--format", "json", "--output", str(out)]) == 0
    document = json.loads(out.read_text(encoding="utf-8"))
    assert document["protocol"] == 1 and len(document["results"]) == 26
    assert [r["label"] for r in document["results"]][:2] == ["00.jpg", "01.jpg"]
    assert capsys.readouterr().out == ""


def test_every_file_failing_is_exit_3(server, tmp_path, capsys):
    (tmp_path / "broken.jpg").write_bytes(b"\xff\xd8nope")
    assert main([str(tmp_path), "--server"]) == 3
    assert main([str(tmp_path / "broken.jpg"), "--server"]) == 3
    assert "broken.jpg" in capsys.readouterr().err


def test_the_request_carries_the_options_of_the_command(server, bear_jpg, monkeypatch, capsys):
    from wildid import client

    sent = []
    real = client.classify

    def spy(paths, options):
        sent.append(options)
        return real(paths, {"model": "bioclip-2"})

    monkeypatch.setattr(client, "classify", spy)
    code = main([str(bear_jpg), "--server", "--crop", "--crop-exact", "--k", "2", "--country",
                 "Kenya", "--taxa", "Mammalia", "--min-score", "0.4"])  # fmt: skip
    assert code == 0
    (options,) = sent
    assert options["model"] == "bioclip-2" and options["k"] == 2
    assert options["crop"] is True and options["crop_exact"] is True
    assert options["second_opinion"] is None and options["detector"] == "mdv6-yolov9-c"
    assert options["geo"] == {
        "continent": None,
        "country": "Kenya",
        "region": None,
        "place_id": None,
        "taxa": "Mammalia",
        "rank": "species",
    }
    assert options["anomaly"] is True and options["min_score"] == 0.4
    sent.clear()
    assert main([str(bear_jpg.parent), "--server", "--geo-auto", "--geo-level", "region"]) == 0
    assert sent[0]["geo"] == {
        "auto": True,
        "level": "region",
        "taxa": "Mammalia,Reptilia,Amphibia,Aves",
        "rank": "species",
    }
    assert sent[0]["anomaly"] is False and sent[0]["crop"] is None and sent[0]["k"] == 3


def test_what_only_a_local_run_can_do_is_refused(server, bear_jpg, capsys):
    for flags in (["--device", "cpu"], ["--precision", "fp16"], ["--workers", "2"],
                  ["--refresh-geo"], ["--write-xmp"]):  # fmt: skip
        assert main([str(bear_jpg), "--server", *flags]) == 1
        assert f"--server cannot be combined with {flags[0]}" in capsys.readouterr().err


def test_a_place_that_was_never_prefetched_is_a_usage_error(server, bear_jpg, capsys):
    assert main([str(bear_jpg), "--server", "--country", "Atlantis"]) == 1
    assert "Atlantis" in capsys.readouterr().err


def test_a_server_whose_model_cannot_load_is_exit_2(isolated_cache, bear_jpg, capsys):
    running = Running(
        ready=False, error="bioclip-2 is not in the local cache; run `wildid prefetch`"
    )
    try:
        assert main([str(bear_jpg), "--server"]) == 2
        assert "not in the local cache" in capsys.readouterr().err
    finally:
        running.stop()


def test_a_block_from_the_server_reads_like_a_block_from_the_local_run():
    predictions = [
        Prediction("Panthera pardus", "Leopard", 0.91234, genus="Panthera", family="Felidae"),
        Prediction("Panthera onca", "", 0.05),
    ]
    detection = Detection(10, 20, 410, 345, 0.9441)
    cheetah = Label.parse("5a9b1344;mammalia;carnivora;felidae;acinonyx;jubatus;cheetah")
    family = Label.parse("df8514b0;mammalia;carnivora;felidae;;;cat family")
    cases = []
    for label, score in ((cheetah, 0.812), (family, 0.4)):
        cases.append(
            FileResult(
                path=Path("/photos/Kenya/DSC1.ARW"),
                label="Kenya/DSC1.ARW",
                ok=True,
                predictions=predictions,
                unconstrained=Prediction("Acinonyx jubatus", "Cheetah", 0.6),
                in_candidates=False,
                crop=CropInfo(True, 0.9441, (409, 325), crop_line(detection, (409, 325))),
                opinion=OpinionInfo(
                    name=label.name,
                    common_name=label.common or "",
                    score=score,
                    verdict=compare(predictions[0], label),
                    line=opinion_line(predictions[0], (label, score)),
                ),
                place_label="Kenya",
                place_candidates=1412,
            )
        )
    cases.append(
        FileResult(
            path=Path("/photos/x.jpg"),
            label="x.jpg",
            ok=True,
            predictions=predictions[:1],
            crop=CropInfo(False, None, None, crop_line(None, None)),
            place_note="no GPS in the file",
        )
    )
    cases.append(FileResult(path=Path("/photos/y.png"), label="y.png", ok=True, predictions=[]))
    for fr in cases:
        local = _render_block(fr, fr.place_label or "Kenya")
        remote = block_from_result(file_result_dict(fr), label=fr.label, place_label="Kenya")
        assert remote == local, fr.label


def test_the_header_of_a_document_is_the_header_of_the_run():
    info = candidates_from_document(
        {
            "candidates": {
                "count": 412,
                "place_label": "Brazil › Mato Grosso",
                "taxa": ["Mammalia", "Reptilia"],
                "fetched": "2026-10-23",
                "rank": "genus",
                "auto_level": None,
                "auto_places": 0,
            }
        }
    )
    assert info.description == (
        "412 species (Brazil › Mato Grosso, genus level; Mammalia,Reptilia; fetched 2026-10-23)"
    )
    assert candidates_from_document({}).description == "full TreeOfLife (0 taxa)"
