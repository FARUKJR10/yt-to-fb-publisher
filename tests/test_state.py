"""Persistent state — Page selection memory, settings, report log."""

from state import StateStore


def test_page_selection_is_remembered(tmp_path):
    store = StateStore(tmp_path / "state.json")
    assert store.selected_page is None
    store.select_page("12345", "Faruk Dreamshot", "https://www.facebook.com/12345/")
    # A fresh store reading the same file still knows the Page.
    again = StateStore(tmp_path / "state.json")
    assert again.selected_page == {
        "id": "12345",
        "name": "Faruk Dreamshot",
        "url": "https://www.facebook.com/12345/",
    }


def test_page_selection_can_be_cleared(tmp_path):
    store = StateStore(tmp_path / "state.json")
    store.select_page("1", "P", "https://www.facebook.com/1/")
    store.clear_page()
    assert StateStore(tmp_path / "state.json").selected_page is None


def test_settings_persist(tmp_path):
    store = StateStore(tmp_path / "state.json")
    store.gemini_api_key = "  key-123  "
    store.part_length_min = 15
    store.crop_position = "left"
    again = StateStore(tmp_path / "state.json")
    assert again.gemini_api_key == "key-123"  # stripped
    assert again.part_length_min == 15
    assert again.crop_position == "left"


def test_report_log_appends_and_survives(tmp_path):
    store = StateStore(tmp_path / "state.json")
    store.add_report("job1", 1, "cut", "Part 1 cut")
    store.add_report("job1", 1, "scheduled", "Part 1 scheduled", url="https://fb/post/1")
    again = StateStore(tmp_path / "state.json")
    assert len(again.data["report"]) == 2
    assert again.data["report"][1]["url"] == "https://fb/post/1"


def test_corrupt_state_file_falls_back_to_defaults(tmp_path):
    p = tmp_path / "state.json"
    p.write_text("{not json", encoding="utf-8")
    store = StateStore(p)
    assert store.selected_page is None
    assert store.part_length_min == 10


def test_job_upsert_replaces_not_duplicates(tmp_path):
    store = StateStore(tmp_path / "state.json")
    store.upsert_job({"id": "j1", "status": "queued"})
    store.upsert_job({"id": "j1", "status": "done"})
    assert len(store.data["jobs"]) == 1
    assert store.data["jobs"][0]["status"] == "done"


def test_concurrent_saves_from_two_threads_do_not_corrupt(tmp_path):
    """Regression: GUI thread + engine thread save at the same time."""
    import json
    import threading

    store = StateStore(tmp_path / "state.json")
    errors: list = []

    def saver(n):
        try:
            for i in range(20):
                store.data["report"].append({"n": n, "i": i})
                store.save()
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=saver, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    with open(tmp_path / "state.json", encoding="utf-8") as fh:
        data = json.load(fh)  # must still be valid JSON
    assert isinstance(data, dict)
