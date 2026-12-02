from claude_phone import registry


def test_new_project_takes_lowest_unowned_extension():
    a = registry.register("a", "repo-a", "main", None, "/a", "tab-a")
    b = registry.register("b", "repo-b", "main", None, "/b", "tab-b")
    assert (a.ext, b.ext) == (301, 302)
    registry.unregister("a")
    assert registry.register("c", "repo-c", "main", None, "/c", "tab-c").ext == 303  # 301 stays repo-a's


def test_new_session_in_same_tab_takes_extension_and_voicemail():
    old = registry.register("old", "repo", "main", None, "/r", "tab")
    registry.add_voicemail("old", old.ext, "repo/main", "Ship it?", None, None)
    new = registry.register("new", "repo", "main", None, "/r", "tab")
    assert new.ext == old.ext
    assert registry.find("old") is None
    assert [v.session_id for v in registry.pending_voicemails()] == ["new"]


def test_find_falls_back_to_tab():
    registry.register("live", "repo", "main", None, "/r", "tab")
    assert registry.find("stale-id", "tab").session_id == "live"


def test_remove_missing():
    registry.register("a", "repo-a", "main", None, "/a", "tab-a")
    registry.register("b", "repo-b", "main", None, "/b", "tab-b")
    gone = registry.remove_missing({"tab-b"})
    assert [s.session_id for s in gone] == ["a"]
    assert [s.session_id for s in registry.all_sessions()] == ["b"]


def test_ringtones_least_used_and_stable():
    rings = [registry.ringtone(f"repo{i}") for i in range(9)]
    assert rings[:8] == list(range(1, 9))
    assert rings[8] == 1
    assert registry.ringtone("repo3") == 4



def test_each_project_keeps_its_extension():
    a = registry.register("a", "todo", "main", None, "/r", "1%1")
    b = registry.register("b", "site", "main", None, "/r", "1%2")
    assert (a.ext, b.ext) == (301, 302)
    registry.unregister("a")
    registry.unregister("b")
    # Started the other way round: same numbers.
    assert registry.register("c", "site", "dev", None, "/r", "1%3").ext == 302
    assert registry.register("d", "todo", "main", None, "/r", "1%4").ext == 301
    # A second session of a running project takes a number no other project owns.
    assert registry.register("e", "todo", "main", None, "/r", "1%5").ext == 303
    assert registry.projects() == [("todo", 301), ("site", 302)]


def test_numbers_are_recycled_when_every_one_is_owned(monkeypatch):
    from claude_phone import config
    real = config.load

    def small():
        s = real()
        s.first_session_ext, s.last_session_ext = 301, 302
        return s
    monkeypatch.setattr(config, "load", small)
    for i, repo in enumerate(["old", "mid"]):
        registry.register(repo, repo, None, None, "/r", f"1%{i}")
        registry.unregister(repo)
    assert registry.register("new", "new", None, None, "/r", "1%9").ext == 301  # "old" was unseen longest
    assert dict(registry.projects()) == {"new": 301, "mid": 302}
