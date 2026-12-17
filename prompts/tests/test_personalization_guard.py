import subprocess
from unittest.mock import MagicMock

import personalization
import pytest

PROD = {"BRAINTRUST_PUSH_TARGET": "prod"}
SLUG_A = "la-p13n-alpha"
SLUG_B = "la-p13n-beta"


@pytest.fixture
def two_prompts(monkeypatch):
    monkeypatch.setattr(
        personalization,
        "PROMPTS",
        [("alpha", SLUG_A, "Alpha", "d"), ("beta", SLUG_B, "Beta", "d")],
    )


def git(cwd, *args):
    return subprocess.run(
        [
            "git",
            "-c",
            "user.email=t@example.com",
            "-c",
            "user.name=t",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )


def make_repo(root, history):
    """A git repo under root/repo with one commit per dict in `history` ({stem: text}). Returns the chapters dir."""
    repo = root / "repo"
    chapters = repo / "chapters"
    chapters.mkdir(parents=True)
    git(repo, "init", "-q")
    for files in history:
        for stem, text in files.items():
            (chapters / f"{stem}.md").write_text(text, encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "chapter")
    return chapters


def write_working(chapters, texts):
    for stem, text in texts.items():
        (chapters / f"{stem}.md").write_text(text, encoding="utf-8")


def live(text, pid="pid-123", version="ver-9"):
    prompt = MagicMock()
    prompt.build.return_value = {"prompt": text}
    prompt.id = pid
    prompt.version = version
    return prompt


def bt_with(lookup):
    """A Braintrust stand-in: load_prompt answers from `lookup` (slug -> prompt or exception)."""
    bt = MagicMock()

    def load_prompt(project, slug):
        assert project == "On Site Agent"
        answer = lookup.get(slug)
        if answer is None:
            raise ValueError(f"Prompt {slug} not found in project On Site Agent.")
        if isinstance(answer, BaseException):
            raise answer
        return answer

    bt.load_prompt.side_effect = load_prompt
    return bt


def use(monkeypatch, chapters, bt):
    monkeypatch.setattr(personalization, "CHAPTERS_DIR", chapters)
    monkeypatch.setattr(personalization, "braintrust", bt)


def created(bt):
    return (
        bt.projects.create.call_count
        + bt.projects.create.return_value.prompts.create.call_count
    )


def test_live_equals_new_text_pushes(tmp_path, monkeypatch, two_prompts, capsys):
    chapters = make_repo(tmp_path, [{"alpha": "A1\n", "beta": "B1\n"}])
    write_working(chapters, {"alpha": "A1\n", "beta": "B1\n"})
    bt = bt_with({SLUG_A: live("A1   \n\n"), SLUG_B: live("B1\n")})
    use(monkeypatch, chapters, bt)
    personalization.push(env=PROD)
    assert bt.projects.create.return_value.prompts.create.call_count == 2
    assert "Pushed: la-p13n-alpha" in capsys.readouterr().out


def test_live_equals_an_older_commit_pushes(tmp_path, monkeypatch, two_prompts):
    chapters = make_repo(
        tmp_path,
        [{"alpha": "A1\n", "beta": "B1\n"}, {"alpha": "A2\n", "beta": "B1\n"}],
    )
    write_working(chapters, {"alpha": "A3\n", "beta": "B1\n"})
    bt = bt_with({SLUG_A: live("A1\n"), SLUG_B: live("B1\n")})
    use(monkeypatch, chapters, bt)
    personalization.push(env=PROD)
    assert bt.projects.create.return_value.prompts.create.call_count == 2


def test_unknown_live_text_refuses_whole_push(
    tmp_path, monkeypatch, two_prompts, capsys
):
    chapters = make_repo(tmp_path, [{"alpha": "A1\n", "beta": "B1\n"}])
    write_working(chapters, {"alpha": "A2\n", "beta": "B2\n"})
    # beta would be safe to replace; alpha was edited in Braintrust, so nothing is created
    bt = bt_with(
        {
            SLUG_A: live("A-edited-in-braintrust\n", pid="pid-A", version="v-42"),
            SLUG_B: live("B1\n"),
        }
    )
    use(monkeypatch, chapters, bt)
    with pytest.raises(SystemExit) as exc:
        personalization.push(env=PROD)
    assert exc.value.code == 1
    assert created(bt) == 0
    err = capsys.readouterr().err
    assert f"REFUSED {SLUG_A}" in err
    assert "pid-A" in err and "v-42" in err
    assert "-A-edited-in-braintrust" in err and "+A2" in err
    assert (
        "copy the Braintrust text into server/chat/V2/prompts/chapters/alpha.md" in err
    )
    assert "--force-overwrite" in err
    assert "Nothing was pushed." in err


def test_missing_slug_is_fine(tmp_path, monkeypatch, two_prompts):
    chapters = make_repo(tmp_path, [{"alpha": "A1\n", "beta": "B1\n"}])
    write_working(chapters, {"alpha": "A1\n", "beta": "B1\n"})
    bt = bt_with({SLUG_B: live("B1\n")})
    use(monkeypatch, chapters, bt)
    personalization.push(env=PROD)
    assert bt.projects.create.return_value.prompts.create.call_count == 2


def test_missing_slug_via_404_is_fine(tmp_path, monkeypatch, two_prompts):
    chapters = make_repo(tmp_path, [{"alpha": "A1\n", "beta": "B1\n"}])
    write_working(chapters, {"alpha": "A1\n", "beta": "B1\n"})
    http_404 = Exception("404 Not Found")
    http_404.response = MagicMock(status_code=404)
    server_error = RuntimeError("wrapper")
    server_error.__cause__ = http_404
    wrapped = ValueError("Prompt not found (not found on server or in local cache)")
    wrapped.__cause__ = server_error
    bt = bt_with({SLUG_A: wrapped, SLUG_B: live("B1\n")})
    use(monkeypatch, chapters, bt)
    personalization.push(env=PROD)
    assert bt.projects.create.return_value.prompts.create.call_count == 2


def test_read_error_refuses_and_creates_nothing(
    tmp_path, monkeypatch, two_prompts, capsys
):
    chapters = make_repo(tmp_path, [{"alpha": "A1\n", "beta": "B1\n"}])
    write_working(chapters, {"alpha": "A1\n", "beta": "B1\n"})
    bt = bt_with({SLUG_A: RuntimeError("connection reset"), SLUG_B: live("B1\n")})
    use(monkeypatch, chapters, bt)
    with pytest.raises(SystemExit) as exc:
        personalization.push(env=PROD)
    assert exc.value.code == 1
    assert created(bt) == 0
    assert "could not read the live prompts" in capsys.readouterr().err


def test_server_500_is_a_read_error_not_missing(tmp_path, monkeypatch, two_prompts):
    chapters = make_repo(tmp_path, [{"alpha": "A1\n", "beta": "B1\n"}])
    write_working(chapters, {"alpha": "A1\n", "beta": "B1\n"})
    http_500 = Exception("500 Server Error")
    http_500.response = MagicMock(status_code=500)
    wrapped = ValueError("Prompt not found (not found on server or in local cache)")
    wrapped.__cause__ = http_500
    bt = bt_with({SLUG_A: wrapped, SLUG_B: live("B1\n")})
    use(monkeypatch, chapters, bt)
    with pytest.raises(SystemExit) as exc:
        personalization.push(env=PROD)
    assert exc.value.code == 1
    assert created(bt) == 0


def test_shallow_history_refuses(tmp_path, monkeypatch, two_prompts, capsys):
    make_repo(
        tmp_path, [{"alpha": "A1\n", "beta": "B1\n"}, {"alpha": "A2\n", "beta": "B1\n"}]
    )
    clone = tmp_path / "shallow"
    subprocess.run(
        [
            "git",
            "clone",
            "-q",
            "--depth",
            "1",
            f"file://{tmp_path / 'repo'}",
            str(clone),
        ],
        check=True,
        capture_output=True,
    )
    chapters = clone / "chapters"
    write_working(chapters, {"alpha": "A3\n", "beta": "B1\n"})
    bt = bt_with({SLUG_A: live("A1\n"), SLUG_B: live("B1\n")})
    use(monkeypatch, chapters, bt)
    with pytest.raises(SystemExit) as exc:
        personalization.push(env=PROD)
    assert exc.value.code == 1
    assert created(bt) == 0
    assert "shallow" in capsys.readouterr().err


def test_shallow_history_refuses_even_when_texts_match(
    tmp_path, monkeypatch, two_prompts, capsys
):
    make_repo(tmp_path, [{"alpha": "A1\n", "beta": "B1\n"}])
    clone = tmp_path / "shallow"
    subprocess.run(
        [
            "git",
            "clone",
            "-q",
            "--depth",
            "1",
            f"file://{tmp_path / 'repo'}",
            str(clone),
        ],
        check=True,
        capture_output=True,
    )
    chapters = clone / "chapters"
    write_working(chapters, {"alpha": "A1\n", "beta": "B1\n"})
    bt = bt_with({SLUG_A: live("A1\n"), SLUG_B: live("B1\n")})
    use(monkeypatch, chapters, bt)
    with pytest.raises(SystemExit) as exc:
        personalization.push(env=PROD)
    assert exc.value.code == 1
    assert created(bt) == 0
    assert "shallow" in capsys.readouterr().err


def test_force_overwrite_skips_guard(tmp_path, monkeypatch, two_prompts):
    chapters = make_repo(tmp_path, [{"alpha": "A1\n", "beta": "B1\n"}])
    write_working(chapters, {"alpha": "A2\n", "beta": "B1\n"})
    bt = bt_with({SLUG_A: live("edited\n"), SLUG_B: live("B1\n")})
    use(monkeypatch, chapters, bt)
    personalization.push(env=PROD, force_overwrite=True)
    assert bt.projects.create.return_value.prompts.create.call_count == 2
    bt.load_prompt.assert_not_called()


def test_sandbox_suffix_skips_guard(tmp_path, monkeypatch, two_prompts):
    chapters = make_repo(tmp_path, [{"alpha": "A1\n", "beta": "B1\n"}])
    write_working(chapters, {"alpha": "A2\n", "beta": "B2\n"})
    bt = bt_with({SLUG_A: live("edited\n"), SLUG_B: live("edited\n")})
    use(monkeypatch, chapters, bt)
    personalization.push(env={"PROMPT_SLUG_OVERRIDE": "me-test"})
    bt.load_prompt.assert_not_called()
    assert bt.projects.create.return_value.prompts.create.call_count == 2


def test_run_guard_refuses_without_pushing(tmp_path, monkeypatch, two_prompts):
    chapters = make_repo(tmp_path, [{"alpha": "A1\n", "beta": "B1\n"}])
    write_working(chapters, {"alpha": "A2\n", "beta": "B1\n"})
    bt = bt_with({SLUG_A: live("edited\n"), SLUG_B: live("B1\n")})
    use(monkeypatch, chapters, bt)
    with pytest.raises(SystemExit) as exc:
        personalization.run_guard()
    assert exc.value.code == 1
    assert created(bt) == 0


def test_history_follows_a_renamed_chapter(tmp_path, monkeypatch, two_prompts):
    """A live text that the repo had under the file's old name is known, not a Braintrust edit."""
    body = "".join(f"line {i}\n" for i in range(20))
    chapters = make_repo(tmp_path, [{"old_name": body}])
    git(chapters, "mv", "old_name.md", "alpha.md")
    git(chapters, "commit", "-q", "-m", "rename")
    write_working(chapters, {"alpha": body + "new last line\n", "beta": "b"})
    git(chapters, "commit", "-aqm", "edit")
    bt = bt_with({SLUG_A: live(body)})
    use(monkeypatch, chapters, bt)
    assert personalization.committed_versions("alpha") == [
        body + "new last line\n",
        body,
        body,
    ]
    assert personalization.guard_problems(bt) == []


def test_history_reads_hebrew_text_whatever_the_locale(
    tmp_path, monkeypatch, two_prompts
):
    monkeypatch.setenv("LC_ALL", "C")
    chapters = make_repo(tmp_path, [{"alpha": "שלום"}])
    use(monkeypatch, chapters, bt_with({}))
    assert personalization.committed_versions("alpha") == ["שלום"]
