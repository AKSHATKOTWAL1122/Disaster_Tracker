"""Spec 006, R1, R7, R8: `dtrack fetch`, `dtrack sources` and `dtrack schedule` from the command line."""

import json
import plistlib
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

from conftest import ASSAM_EVENTS, ASSAM_HITS, FakeExtractor, FakeSearch
from disaster_tracker.cli import main
from disaster_tracker.feeds import FeedError, FeedItem, SourceSkipped
from disaster_tracker.schedule import LABEL, LaunchAgent, run_lock
from test_fetch import CRICKET, FLOOD, FakeFetcher, html, items, lister

SOURCES = """
[[rss]]
name = "Paper"
url = "https://paper.example/rss"

[[gdelt]]
name = "GDELT"
query = "flood sourcecountry:IN"

[[reliefweb]]
name = "ReliefWeb"
countries = ["IND"]

[keywords]
ta = ["வெள்ளம்"]
"""


def url(n) -> str:
    return f"https://paper.example/story/{n}"


@pytest.fixture
def sources_file(tmp_path) -> Path:
    path = tmp_path / "sources.toml"            # the current folder (S006-1.1)
    path.write_text(SOURCES, encoding="utf-8")
    return path


class CountingLister:
    def __init__(self, listings):
        self.inner = lister(listings)
        self.asked: list[str] = []

    def __call__(self, source):
        self.asked.append(source.name)
        return self.inner(source)


def run(cli_settings, argv, listings=None, pages=None, extractor=None):
    listings = listings if listings is not None else {
        "Paper": [FeedItem(url(1), "Six dead in Dhemaji", "Paper", date(2026, 12, 4)),
                  FeedItem(url(2), "Assam beat Odisha", "Paper", date(2026, 12, 3))],
        "GDELT": FeedError("GDELT answered: Please limit requests to one every 5 seconds"),
        "ReliefWeb": SourceSkipped("DT_RELIEFWEB_APPNAME is not set"),
    }
    pages = pages if pages is not None else {url(1): html("Six dead in Dhemaji", FLOOD),
                                             url(2): html("Assam beat Odisha", CRICKET)}
    the_lister, fetcher = CountingLister(listings), FakeFetcher(pages)
    extractor = extractor or FakeExtractor(ASSAM_EVENTS)
    code = main(["fetch", *argv], extractor=extractor, search=FakeSearch(ASSAM_HITS), settings=cli_settings,
                sleep=lambda _s: None, lister=the_lister, fetcher=fetcher)
    return code, the_lister, fetcher, extractor


# ------------------------------------------------------------------------ fetch ----

def test_fetch_prints_sources_items_and_a_summary_and_exports_both_layers(cli_settings, sources_file, capsys):
    """S006-7.4: a line per source, a line per item (status and why), a summary; both map layers written."""
    code, _, _, _ = run(cli_settings, [])
    out = capsys.readouterr().out
    assert "Listing 3 source(s):" in out
    assert "  Paper (rss): 2 listed, 2 new" in out
    assert "  GDELT (gdelt): FAILED: FeedError: GDELT answered: Please limit requests" in out
    assert "  ReliefWeb (reliefweb): skipped: DT_RELIEFWEB_APPNAME is not set" in out
    assert "Processing 2 pending item(s), newest first, at most 30 to the LLM:" in out
    assert "  [1/2] ingested as article #1, 3 event(s)" in out and "[en] | Six dead in Dhemaji" in out
    assert "  [2/2] irrelevant: no hazard word [en] | Assam beat Odisha" in out
    assert "2 item(s) processed: 1 ingested, 1 irrelevant. 1 article(s) sent to the LLM; 3 event(s) saved." in out
    layer = json.loads(cli_settings.geojson_path.read_text("utf-8"))
    assert layer["features"] and cli_settings.landmarks_path.exists()
    assert code == 1                                           # GDELT failed (S006-7.5)


def test_fetch_exits_0_when_every_source_was_listed_or_skipped(cli_settings, sources_file):
    """S006-7.5: 0 when no source and no item failed; a skipped source is not a failure."""
    listings = {"Paper": [FeedItem(url(1))], "GDELT": [], "ReliefWeb": SourceSkipped("no app name")}
    code, _, _, _ = run(cli_settings, [], listings, {url(1): html("Six dead", FLOOD)})
    assert code == 0


def test_fetch_exits_1_when_an_item_failed(cli_settings, sources_file):
    """S006-7.5: an item that failed (here, its download) makes the exit status 1."""
    listings = {"Paper": [FeedItem(url(1))], "GDELT": [], "ReliefWeb": []}
    code, _, _, _ = run(cli_settings, [], listings, {url(1): ConnectionResetError("reset")})
    assert code == 1


def test_fetch_can_run_only_named_sources(cli_settings, sources_file, capsys):
    """S006-2.1: --source NAME (repeatable) lists only those sources."""
    code, the_lister, _, _ = run(cli_settings, ["--source", "GDELT", "--source", "ReliefWeb"])
    assert the_lister.asked == ["GDELT", "ReliefWeb"] and code == 1
    assert "Listing 2 source(s):" in capsys.readouterr().out


def test_fetch_max_articles_limits_the_llm_requests(cli_settings, sources_file, capsys):
    """S006-7.2: --max-articles N; the summary says how many wait."""
    listings = {"Paper": [FeedItem(url(n), published_on=date(2026, 12, 5 - n)) for n in range(3)], "GDELT": [],
                "ReliefWeb": []}
    pages = {url(n): html(f"F{n}", FLOOD.replace("six", ("seven", "eight", "nine")[n])) for n in range(3)}
    code, _, _, extractor = run(cli_settings, ["--max-articles", "2"], listings, pages)
    assert len(extractor.calls) == 2 and code == 0
    assert "1 item(s) left pending for the next run." in capsys.readouterr().out


@pytest.mark.parametrize("text", ["[[rss]]\nname = 'Paper'", "rss = ["])
@pytest.mark.parametrize("command", ["fetch", "sources"])
def test_a_bad_sources_file_exits_2_without_a_request(cli_settings, tmp_path, capsys, text, command):
    """S006-1.2: fetch and sources exit 2 with the file and the problem; no source is asked."""
    (tmp_path / "sources.toml").write_text(text, encoding="utf-8")
    the_lister = CountingLister({})
    code = main([command], extractor=FakeExtractor([]), search=FakeSearch(), settings=cli_settings,
                 lister=the_lister, fetcher=FakeFetcher({}))
    assert code == 2 and the_lister.asked == []
    assert capsys.readouterr().err.startswith("error: sources.toml: ")


def test_a_missing_sources_file_exits_2(cli_settings, capsys):
    """S006-1.2: no sources.toml -> 2, pointing at the example."""
    code = main(["fetch"], extractor=FakeExtractor([]), search=FakeSearch(), settings=cli_settings,
                lister=CountingLister({}), fetcher=FakeFetcher({}))
    assert code == 2 and "sources.example.toml" in capsys.readouterr().err


def test_an_unknown_source_name_exits_2(cli_settings, sources_file, capsys):
    """S006-1.2, S006-2.1: --source with a name the file doesn't have."""
    code, the_lister, _, _ = run(cli_settings, ["--source", "Papr"])
    assert code == 2 and the_lister.asked == [] and "no source named 'Papr'" in capsys.readouterr().err


def test_fetch_without_an_api_key_exits_2_without_a_request(cli_settings, sources_file, capsys):
    """S006-7.5: a problem in the settings is 2, found before any request."""
    the_lister = CountingLister({})
    code = main(["fetch"], search=FakeSearch(), settings=cli_settings, lister=the_lister, fetcher=FakeFetcher({}))
    assert code == 2 and the_lister.asked == [] and "GOOGLE_API_KEY" in capsys.readouterr().err


def test_control_c_exits_130(cli_settings, sources_file, capsys):
    """S006-7.5: interrupted -> 130; what was saved is kept."""
    listings = {"Paper": [FeedItem(url(1), published_on=date(2026, 12, 5)),
                          FeedItem(url(2), published_on=date(2026, 12, 4))], "GDELT": [], "ReliefWeb": []}
    code, _, _, _ = run(cli_settings, [], listings, {url(1): html("Six dead", FLOOD), url(2): KeyboardInterrupt()})
    assert code == 130 and "Interrupted" in capsys.readouterr().err


def test_a_second_fetch_while_one_runs_changes_nothing(cli_settings, sources_file, sessions, capsys):
    """S006-8.1: the lock is held -> a message, exit 0, nothing listed or saved."""
    with run_lock(cli_settings.data_dir):
        code, the_lister, _, extractor = run(cli_settings, [])
    assert code == 0 and the_lister.asked == [] and extractor.calls == []
    assert "another `dtrack fetch` is running" in capsys.readouterr().out
    assert items(sessions) == {}


def test_a_finished_or_crashed_run_doesnt_block_the_next(cli_settings, sources_file, tmp_path):
    """S006-8.1: the lock goes with the process, so a killed run leaves no stale lock."""
    script = f"import os, sys; sys.path.insert(0, {str(Path(__file__).parents[1] / 'src')!r})\n" \
             "from disaster_tracker.schedule import run_lock\nfrom pathlib import Path\n" \
             f"with run_lock(Path({str(cli_settings.data_dir)!r})):\n    os._exit(9)\n"
    assert subprocess.run([sys.executable, "-c", script], check=False).returncode == 9
    code, the_lister, _, _ = run(cli_settings, [])
    assert the_lister.asked == ["Paper", "GDELT", "ReliefWeb"]


# ---------------------------------------------------------------------- sources ----

def test_sources_shows_each_source_its_items_and_its_last_listing(cli_settings, sources_file, capsys):
    """S006-1.3: kind, what it watches, items by status, last good listing, last error; no request, no key."""
    run(cli_settings, [])
    capsys.readouterr()
    the_lister = CountingLister({})
    assert main(["sources"], settings=cli_settings, lister=the_lister, fetcher=FakeFetcher({})) == 0
    out = capsys.readouterr().out
    assert the_lister.asked == []
    assert "Paper (rss) https://paper.example/rss" in out
    assert "UTC: 2 items, 2 new | items: 1 ingested, 1 irrelevant" in out
    assert 'GDELT (gdelt) "flood sourcecountry:IN", 1d' in out
    assert "never listed | last attempt" in out and "FAILED: FeedError: GDELT answered" in out
    assert "ReliefWeb (reliefweb) all reports in IND" in out and "SKIPPED: DT_RELIEFWEB_APPNAME" in out
    assert "Extra hazard words: ta: வெள்ளம்" in out


# --------------------------------------------------------------------- schedule ----

class FakeLaunchctl:
    def __init__(self, fail: str | None = None):
        self.calls: list[list[str]] = []
        self.loaded = False
        self.fail = fail

    def __call__(self, args):
        self.calls.append(args)
        verb = args[1]
        code = 0
        if verb == self.fail:
            code = 5
        elif verb == "bootstrap":
            self.loaded = True
        elif verb == "bootout":
            code, self.loaded = (0 if self.loaded else 3), False
        elif verb == "print":
            code = 0 if self.loaded else 113
        return subprocess.CompletedProcess(args, code, "", "Bootstrap failed: 5: Input/output error" if code else "")


def schedule(cli_settings, argv, tmp_path, system="Darwin", launchctl=None):
    launchctl = launchctl or FakeLaunchctl()
    agent = LaunchAgent(tmp_path / "home", 501, run=launchctl)
    return main(["schedule", *argv], settings=cli_settings, system=system, agent=agent), agent, launchctl


def test_schedule_prints_a_launchd_agent_on_macos(cli_settings, tmp_path, capsys):
    """S006-8.2, S006-8.4: every N minutes, in this folder, this Python, output to fetch.log; nothing installed."""
    code, agent, launchctl = schedule(cli_settings, ["--every", "30", "--max-articles", "10"], tmp_path)
    out = capsys.readouterr().out
    plist = plistlib.loads(out[out.index("<?xml"):out.index("</plist>") + 8].encode())
    assert code == 0 and not agent.path.exists() and launchctl.calls == []
    assert plist["ProgramArguments"] == [sys.executable, "-m", "disaster_tracker", "fetch", "--max-articles", "10"]
    assert plist["StartInterval"] == 1800 and plist["RunAtLoad"] is False
    assert plist["WorkingDirectory"] == str(Path.cwd())
    assert plist["StandardOutPath"] == str((cli_settings.data_dir / "fetch.log").absolute())
    assert plist["Label"] == LABEL


@pytest.mark.parametrize(("minutes", "when"), [(15, "*/15 * * * *"), (45, "*/45 * * * *"), (60, "0 */1 * * *"),
                                               (180, "0 */3 * * *"), (1440, "0 0 * * *")])
def test_schedule_prints_a_crontab_line_elsewhere(cli_settings, tmp_path, capsys, minutes, when):
    """S006-8.2, S006-8.4: cd to this folder, this Python, output appended to fetch.log."""
    code, _, _ = schedule(cli_settings, ["--every", str(minutes)], tmp_path, system="Linux")
    line = capsys.readouterr().out.splitlines()[-1]
    assert code == 0
    assert line == (f"{when} cd {Path.cwd()} && {sys.executable} -m disaster_tracker fetch >> "
                    f"{(cli_settings.data_dir / 'fetch.log').absolute()} 2>&1")


@pytest.mark.parametrize(("argv", "system"), [(["--every", "14"], "Darwin"), (["--every", "5"], "Linux"),
                                              (["--every", "90"], "Linux"), (["--install"], "Darwin")])
def test_schedule_refuses_a_bad_interval(cli_settings, tmp_path, capsys, argv, system):
    """S006-8.2: under 15 minutes is refused (2); so is an interval cron can't express, and --install alone."""
    code, agent, _ = schedule(cli_settings, argv, tmp_path, system=system)
    assert code == 2 and not agent.path.exists() and "error:" in capsys.readouterr().err


def test_schedule_installs_shows_and_removes_the_agent_on_macos(cli_settings, tmp_path, capsys):
    """S006-8.3: --install writes and loads it (no run now); alone: installed and how often; --remove: gone."""
    launchctl = FakeLaunchctl()
    code, agent, _ = schedule(cli_settings, ["--every", "60", "--install"], tmp_path, launchctl=launchctl)
    assert code == 0 and agent.path == tmp_path / "home" / "Library" / "LaunchAgents" / f"{LABEL}.plist"
    assert plistlib.loads(agent.path.read_bytes())["StartInterval"] == 3600
    assert [c[1] for c in launchctl.calls] == ["bootout", "bootstrap"]
    assert launchctl.calls[1] == ["launchctl", "bootstrap", "gui/501", str(agent.path)]
    assert "the first time in 60 minutes" in capsys.readouterr().out

    schedule(cli_settings, [], tmp_path, launchctl=launchctl)
    assert "Installed:" in (out := capsys.readouterr().out) and "every 60 minutes" in out and "loaded" in out

    code, _, _ = schedule(cli_settings, ["--remove"], tmp_path, launchctl=launchctl)
    assert code == 0 and not agent.path.exists() and not launchctl.loaded
    schedule(cli_settings, [], tmp_path, launchctl=launchctl)
    assert "No schedule is installed" in capsys.readouterr().out


def test_install_makes_the_log_folder(tmp_path):
    """S006-8.3, S006-8.4: launchd doesn't create the folder of its output file, so --install does."""
    from disaster_tracker.config import load_settings

    settings = load_settings(env={"DT_DATA_DIR": str(tmp_path / "new" / "data")})
    code, _, _ = schedule(settings, ["--every", "60", "--install"], tmp_path)
    assert code == 0 and (tmp_path / "new" / "data").is_dir()


def test_installing_again_replaces_the_agent(cli_settings, tmp_path):
    """S006-8.3: a second --install unloads the old job before loading the new one."""
    launchctl = FakeLaunchctl()
    schedule(cli_settings, ["--every", "60", "--install"], tmp_path, launchctl=launchctl)
    _, agent, _ = schedule(cli_settings, ["--every", "30", "--install"], tmp_path, launchctl=launchctl)
    assert [c[1] for c in launchctl.calls] == ["bootout", "bootstrap", "bootout", "bootstrap"]
    assert plistlib.loads(agent.path.read_bytes())["StartInterval"] == 1800 and launchctl.loaded


def test_a_failed_load_is_an_error(cli_settings, tmp_path, capsys):
    """S006-8.3: launchctl refusing the agent is reported, exit 2."""
    code, _, _ = schedule(cli_settings, ["--every", "60", "--install"], tmp_path,
                          launchctl=FakeLaunchctl(fail="bootstrap"))
    assert code == 2 and "launchctl could not load" in capsys.readouterr().err


@pytest.mark.parametrize("flag", ["--install", "--remove"])
def test_install_and_remove_exit_2_off_macos_and_say_what_to_do(cli_settings, tmp_path, capsys, flag):
    """S006-8.3: elsewhere --install and --remove exit 2 and print the crontab line to add or delete."""
    code, agent, launchctl = schedule(cli_settings, ["--every", "30", flag], tmp_path, system="Linux")
    err = capsys.readouterr().err
    assert code == 2 and launchctl.calls == [] and not agent.path.exists()
    assert "crontab -e" in err
    if flag == "--install":
        assert "*/30 * * * * cd " in err
