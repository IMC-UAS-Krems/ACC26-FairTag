"""CI/CD scripts in scripts/: versioning, PR-title check, carbon gate and the CI footprint.

git, the network and CodeCarbon are replaced by fakes, so no test needs a repository or a cluster.
"""

import io
import json
import subprocess
import sys
import types
import urllib.error

import pytest

import carbon_gate
import check_commits
import measure_emissions
import next_version
import push_emissions

# --- next_version ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("messages", "kind"),
    [
        (["fix: typo in score"], "patch"),
        (["perf(api): faster matching"], "patch"),
        (["feat: add audit endpoint", "fix: x"], "minor"),
        (["feat(api)!: new score format"], "major"),
        (["refactor: x\n\nBREAKING CHANGE: weights file renamed"], "major"),
        (["fix: x", "feat: y", "chore!: drop python 3.11"], "major"),
        (["docs: readme", "ci: cache", "chore: deps", "Merge pull request #3"], None),
        ([], None),
    ],
)
def test_bump_kind(messages, kind):
    assert next_version.bump_kind(messages) == kind


@pytest.mark.parametrize(
    ("current", "kind", "expected"),
    [
        ((1, 2, 3), "patch", (1, 2, 4)),
        ((1, 2, 3), "minor", (1, 3, 0)),
        ((1, 2, 3), "major", (2, 0, 0)),
        ((1, 2, 3), None, None),
    ],
)
def test_next_version(current, kind, expected):
    assert next_version.next_version(current, kind) == expected


def test_parse_version():
    assert next_version.parse_version("v1.10.0") == (1, 10, 0)
    assert next_version.parse_version("2.0.1") == (2, 0, 1)
    with pytest.raises(next_version.VersionError, match="latest"):
        next_version.parse_version("latest")


def _fake_git(tag, log):
    def git(*args):
        if args[0] == "describe":
            if tag is None:
                raise subprocess.CalledProcessError(128, "git describe")
            return tag + "\n"
        assert args[0] == "log"
        assert args[-1] == (f"{tag}..HEAD" if tag else "HEAD")
        return "\x00".join(log) + "\x00"

    return git


def test_compute_first_release_without_tag():
    assert next_version.compute(_fake_git(None, ["feat: initial skeleton\n"])) == (None, "0.1.0")


def test_compute_from_existing_tag():
    assert next_version.compute(_fake_git("v0.3.1", ["fix: a\n", "docs: b\n"])) == ("v0.3.1", "0.3.2")


def test_compute_no_release():
    assert next_version.compute(_fake_git("v1.0.0", ["docs: only docs\n"])) == ("v1.0.0", None)


def test_main_writes_github_output(tmp_path, monkeypatch, capsys):
    out = tmp_path / "out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    assert next_version.main(_fake_git("v1.2.3", ["feat: x\n"])) == 0
    assert out.read_text() == "released=true\nversion=1.3.0\ntag=v1.3.0\n"
    assert "v1.2.3 -> v1.3.0" in capsys.readouterr().out

    out.unlink()
    next_version.main(_fake_git("v1.2.3", ["chore: x\n"]))
    assert out.read_text() == "released=false\nversion=\ntag=\n"


def test_write_outputs_without_github_env(monkeypatch):
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    next_version.write_outputs("1.0.0")  # no error, nothing written


def test_real_git_helper_is_used_by_default(monkeypatch):
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        return types.SimpleNamespace(stdout="ok")

    monkeypatch.setattr(next_version.subprocess, "run", fake_run)
    assert next_version._git("status") == "ok"
    assert calls == [["git", "status"]]


# --- check_commits --------------------------------------------------------------


@pytest.mark.parametrize(
    "subject",
    [
        "feat: add helm chart",
        "fix(scaler): reject replicas > 1",
        "feat(api)!: rename endpoint",
        "ci: cache docker layers",
        "Merge pull request #12 from x/y",
        'Revert "feat: x"',
    ],
)
def test_valid_commit_subjects(subject):
    assert check_commits.is_valid(subject)


@pytest.mark.parametrize("subject", ["add helm chart", "Feat: x", "feat:missing space", "feature: x", "fix: "])
def test_invalid_commit_subjects(subject):
    assert not check_commits.is_valid(subject)


def test_check_commits_main(capsys):
    assert check_commits.main(["feat: a", "fix: b", ""]) == 0
    assert check_commits.main(["feat: a", "updated stuff"]) == 1
    assert "updated stuff" in capsys.readouterr().out


# --- carbon_gate ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("level", "force", "expected"),
    [
        ("GREEN", False, (True, True)),
        ("AMBER", False, (True, False)),
        ("RED", False, (False, False)),
        ("RED", True, (True, True)),
    ],
)
def test_decide(level, force, expected):
    assert carbon_gate.decide(level, force) == expected


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_fetch_level_reads_controller(monkeypatch):
    body = json.dumps({"level": "red", "intensity": 410, "source": "simulated"}).encode()
    monkeypatch.setattr(carbon_gate.urllib.request, "urlopen", lambda url, timeout: _Resp(body))
    level, source = carbon_gate.fetch_level("http://x:30081/")
    assert level == "RED"
    assert "410" in source


def test_fetch_level_unknown_level_fails_open(monkeypatch):
    monkeypatch.setattr(carbon_gate.urllib.request, "urlopen", lambda url, timeout: _Resp(b'{"level": "PURPLE"}'))
    assert carbon_gate.fetch_level("http://x")[0] == "AMBER"


def test_fetch_level_unreachable_fails_open(monkeypatch):
    def boom(url, timeout):
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(carbon_gate.urllib.request, "urlopen", boom)
    level, source = carbon_gate.fetch_level("http://x")
    assert level == "AMBER"
    assert "fail-open" in source


def test_gate_main_writes_outputs_and_summary(tmp_path, monkeypatch):
    out, summary = tmp_path / "out", tmp_path / "summary"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))

    assert carbon_gate.main(["--url", "http://x"], fetch=lambda url: ("RED", "test")) == 0
    assert out.read_text() == "level=RED\ndeploy=false\nheavy=false\n"
    assert "Level **RED**" in summary.read_text()

    out.unlink()
    carbon_gate.main(["--url", "http://x", "--force", "true"], fetch=lambda url: ("RED", "test"))
    assert out.read_text() == "level=RED\ndeploy=true\nheavy=true\n"


def test_gate_main_without_github_env(monkeypatch, capsys):
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    carbon_gate.main(["--url", "http://x"], fetch=lambda url: ("GREEN", "test"))
    assert "deploy=True heavy=True" in capsys.readouterr().out


# --- measure_emissions (CodeCarbon replaced by a fake) --------------------------


class _FakeTracker:
    instances = []

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.started = self.stopped = False
        _FakeTracker.instances.append(self)

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True
        return 0.0012  # kg


@pytest.fixture
def fake_codecarbon(monkeypatch):
    _FakeTracker.instances.clear()
    monkeypatch.setitem(sys.modules, "codecarbon", types.SimpleNamespace(OfflineEmissionsTracker=_FakeTracker))


def test_measure_emissions_returns_command_exit_code(fake_codecarbon, tmp_path, capsys):
    ran = []

    def run(cmd):
        ran.append(cmd)
        return types.SimpleNamespace(returncode=3)

    argv = ["--project", "t", "--output", str(tmp_path / "em"), "--", "pytest", "-q"]
    assert measure_emissions.main(argv, run=run) == 3
    assert ran == [["pytest", "-q"]]
    tracker = _FakeTracker.instances[0]
    assert tracker.started and tracker.stopped
    assert tracker.kwargs["country_iso_code"] == "AUT"
    assert (tmp_path / "em").is_dir()
    assert "1.200 gCO2e" in capsys.readouterr().out


def test_measure_emissions_stops_tracker_even_if_command_crashes(fake_codecarbon, tmp_path):
    def run(cmd):
        raise OSError("not found")

    with pytest.raises(OSError):
        measure_emissions.main(["--output", str(tmp_path), "--", "nope"], run=run)
    assert _FakeTracker.instances[0].stopped


def test_measure_emissions_requires_command():
    with pytest.raises(SystemExit):
        measure_emissions.main(["--project", "x"])


# --- push_emissions (CI footprint -> Pushgateway -> Grafana) ---------------------

CSV_HEADER = "timestamp,project_name,duration,emissions,energy_consumed\n"


def emissions_csv(tmp_path, *rows: str):
    path = tmp_path / "emissions.csv"
    path.write_text(CSV_HEADER + "".join(rows), encoding="utf-8")
    return path


def test_push_emissions_sends_the_last_run_in_grams_and_wh(tmp_path, capsys):
    path = emissions_csv(tmp_path, "t1,ci,10,0.001,0.002\n", "t2,ci,62.5,0.0005,0.004\n")
    sent = []
    assert push_emissions.main([str(path), "--url", "http://pg/"], send=lambda *a: sent.append(a)) == 0
    url, project, text = sent[0]
    assert (url, project) == ("http://pg/", "ci-tests")
    assert "fairtag_ci_co2_grams 0.5\n" in text
    assert "fairtag_ci_energy_wh 4.0\n" in text
    assert "fairtag_ci_duration_seconds 62.5\n" in text
    assert "# TYPE fairtag_ci_co2_grams gauge" in text
    assert "pushed" in capsys.readouterr().out


@pytest.mark.parametrize(
    "rows",
    [(), ("t,ci,10,not-a-number,0.002\n",)],
    ids=["no run", "bad value"],
)
def test_push_emissions_never_fails_ci_on_bad_data(tmp_path, capsys, rows):
    path = emissions_csv(tmp_path, *rows)
    assert push_emissions.main([str(path), "--url", "http://pg"], send=lambda *a: pytest.fail("pushed")) == 0
    assert "not pushed" in capsys.readouterr().out


def test_push_emissions_never_fails_ci_without_a_cluster(tmp_path, capsys):
    def unreachable(*args):
        raise urllib.error.URLError("connection refused")

    path = emissions_csv(tmp_path, "t,ci,10,0.001,0.002\n")
    assert push_emissions.main([str(path), "--url", "http://pg"], send=unreachable) == 0
    assert "connection refused" in capsys.readouterr().out


def test_push_emissions_missing_file_is_a_warning(tmp_path, capsys):
    assert push_emissions.main([str(tmp_path / "none.csv"), "--url", "http://pg"]) == 0
    assert "cannot read" in capsys.readouterr().out


def test_push_uses_put_on_the_job_path(monkeypatch):
    seen = {}

    class Answer(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def urlopen(req, timeout):
        seen.update(url=req.full_url, method=req.get_method(), body=req.data)
        return Answer()

    monkeypatch.setattr(push_emissions.urllib.request, "urlopen", urlopen)
    push_emissions.push("http://pg/", "ci-tests", "x 1\n")
    assert seen == {"url": "http://pg/metrics/job/ci-tests", "method": "PUT", "body": b"x 1\n"}
