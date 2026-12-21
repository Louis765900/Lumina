"""A resumed scan starts again from the beginning: the files of the
interrupted run must not be listed twice."""

from app.workers.scan_worker import ScanWorker, dedupe_files


def _jpg(offset, name="recovered_jpg_0001.jpg", **extra):
    return {"name": name, "type": "JPG", "offset": offset, "size_kb": 10,
            "device": "E:", "integrity": 90, **extra}


def test_dedupe_keeps_first_copy_of_each_file():
    files = [
        _jpg(4096),
        _jpg(8192),
        _jpg(4096, name="recovered_jpg_0007.jpg"),   # same file, new number
        _jpg(4096, mft_path="/Photos/a.jpg"),        # named by the filesystem
        _jpg(4096, mft_path="/Photos/b.jpg"),        # another entry, same cluster
        {**_jpg(4096), "type": "jpg"},               # type case differs
    ]
    out = dedupe_files(files)
    assert out == [files[0], files[1], files[3], files[4]]


def test_resumed_scan_does_not_list_files_twice(qapp, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    preloaded = [_jpg(4096), _jpg(8192)]
    worker = ScanWorker({"device": "E:", "scan_mode": "deep"}, preloaded_files=preloaded)

    def fake_run_real():
        # The new run finds the same two files again, plus a third one.
        worker._found_files.extend([_jpg(4096, name="x.jpg"), _jpg(8192), _jpg(12288)])

    monkeypatch.setattr(worker, "_run_real", fake_run_real)
    got: list[list[dict]] = []
    worker.finished.connect(got.append)
    worker.run()
    assert [f["offset"] for f in got[0]] == [4096, 8192, 12288]


def test_fresh_scan_is_left_alone(qapp, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    worker = ScanWorker({"device": "E:", "scan_mode": "deep"})
    monkeypatch.setattr(
        worker, "_run_real", lambda: worker._found_files.extend([_jpg(4096), _jpg(4096)])
    )
    got: list[list[dict]] = []
    worker.finished.connect(got.append)
    worker.run()
    assert len(got[0]) == 2
